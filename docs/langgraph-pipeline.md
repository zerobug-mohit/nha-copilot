# Chat pipeline (LangGraph) and clarification engine

**Audience:** engineers deploying or extending the co-pilot, including teams
running it on a self-hosted open model (e.g. Gemma on vLLM).

The "Chat with Data" tab now runs on a step-by-step **LangGraph** pipeline
(`POST /chat/stream`). It replaces the single large prompt used by the original
pipeline (`POST /chat/message`, still available for compatibility). Data
Explorer uses the same graph in a no-pause "auto" mode.

## Why it changed

The original pipeline sent the whole of `GOVERNANCE.md` (~34k characters) plus
every table schema in one prompt, and asked the model to classify, clarify,
plan and write SQL in a single JSON answer. GPT-4.1 handles that; smaller open
models (~26B parameters) lose accuracy. The graph splits the work into small,
checkable steps and gives each step only the governance it needs.

| | Original (`/chat/message`) | Graph (`/chat/stream`) |
|---|---|---|
| Prompt to write SQL | all 9 tables, ~34k chars | only the chosen tables, ~11–17k chars |
| Clarifying questions | model's choice, mixed into the SQL call | dedicated step; asks, then confirms |
| SQL errors | one retry after execution fails | BigQuery dry run first; up to 3 repair attempts |
| Empty results | returned as-is | re-checked once (filters, coded values) |
| User sees | a spinner | each step live (plan, tables, checks, rows) |

## The flow

```
guard ─┬─ breaks a guardrail ─▶ finish (fixed reply; no model, no BigQuery)
       └─▶ resolve ─▶ ground ─▶ understand ─┬─ chat / out of scope ───▶ finish
                                 ├─ unsure ─▶ ask_clarify (PAUSE) ─▶ ground ─▶ understand
                                 └─ reason ─┬─ readings differ ─▶ ask_clarify (PAUSE) ─▶ ground …
                                            └─ clear ─▶ confirm (PAUSE) ─┬─ "not quite" ─▶ ground
                                                                         └─ "yes" ─▶ plan
plan ─┬─ doubt ─▶ ask_clarify (PAUSE, late) ─▶ plan
      └─▶ write_sql ─▶ check_sql ─┬─ ok ─▶ run_query ─┬─ rows ─▶ analyze ─▶ finish
              ▲                   │                   └─ no data (once) ─┐
              └───── repair ──────┴─ error (≤ SQL_MAX_ATTEMPTS) ─────────┘
          attempts exhausted ─▶ rescue ─┬─ something unclear ─▶ ask_clarify (PAUSE, late) ─▶ plan
                                        └─ technical ─▶ finish (honest reason)
```

The data comes first: `ground` runs **before** `understand`, so the
interpretation (and the confirm card) is built on what the words mean in this
database, not on a guess the data later contradicts.

| Step | Kind | What it does |
|---|---|---|
| `guard` | code | Guardrails on the message before anything else (`app/guardrails.py`, `docs/guardrails.md`): no SQL/code, no edits, no bulk data, no personal data, no instruction override, length limit |
| `resolve` | code | Place names → LGD codes, time phrases → date ranges |
| `ground` | LLM + code | Links each restricting phrase to **real stored values** (see "Knowing the data" below); unverifiable phrases become evidence-based questions; runs before `understand` |
| `understand` | LLM | Intent; interpretation (metric, where, period, breakdown, filters); only the ambiguities that change the answer; knows the caller's role |
| `reason` | LLM (thinking) + code | Lists every materially different reading of the question across measure, scope, period, breakdown, comparison base, qualifiers and ranking; readings that give different numbers become a question; defaults become assumptions on the confirm card (`CLARIFY_REASONING`) |
| `ask_clarify` | pause | Shows up to 3 questions with tappable options; early answers go back to `ground`/`understand` (max `CLARIFY_MAX_ROUNDS`), late ones (from `plan` or `rescue`) back to `plan` with a fresh attempt budget (max `CLARIFY_LATE_MAX_ROUNDS`) |
| `rescue` | LLM (thinking) | Every attempt failed — or an empty answer stands because nothing passed a threshold ("share < 20%") — decides whether something in the request is unclear or has another reading (→ ask) or not (→ honest failure, or the "none" answer with the values' real range) |
| `confirm` | pause | "Did I understand correctly?" — *Yes* continues; *Not quite* + a correction goes back to `understand` |
| `plan` | LLM | Picks tables and writes 2–6 plain-language steps (shown to the user); may raise a `doubt` that pauses for the user |
| `write_sql` | LLM | One SELECT from the plan, with only the chosen tables' governance |
| `check_sql` | code | ASCII → SELECT-only + PII → join lint → **data checks** (filter values exist, no invented period, no double counting, no filters the user didn't ask for, every grounded filter applied) → role access → BigQuery dry run |
| `run_query` | code | Executes; on no data, tests each condition alone, re-checks once, then answers honestly ("no rows match X; data runs from … to …") |
| `analyze` | LLM | Summary, insights, chart |
| `finish` | code | Final payload, session history, query log |

Safety, access control and execution stay deterministic code. A write
statement or PII column is refused outright, with no repair attempt. A role
violation returns the access message without running anything.

## Code map (`backend/app/graph/`)

| File | Contents |
|---|---|
| `builder.py` | Graph wiring, SQLite checkpointer, `stream_turn()` (UI) and `run_auto()` (Explorer/evals) |
| `nodes.py` | The steps and routing functions |
| `prompts.py` | Per-step system prompts and JSON schemas |
| `governance.py` | Slices `GOVERNANCE.md` by `## N.` section for each step |
| `state.py` | Graph state; `TURN_DEFAULTS` resets per-turn keys |
| `grounding.py` | Phrase → real value mapping, verification, region expansion, code glossary, grain question, settled-question check |
| `sql_verify.py` | Data-aware SQL checks: literals, invented periods, fan-out, join coverage, grounded-filter coverage, empty-result diagnosis |
| `sql_fix.py` | Code repairs applied before the checks: lookup joins made one row per key (proven by a data probe), CTE aliases used as tables, LIMITs nobody asked for; and after a database error: a column missing from a CTE (proven on the CTE's own rows) |
| `plain.py` | Plain language for users: rewrites table/column names and SQL fragments in every step, card and answer |
| `../guardrails.py` | The guardrail list (`RULES`), the input guard, the off-topic check and the raw-row cap (see `docs/guardrails.md`) |
| `speculate.py` | Work ahead while the confirm card waits: plan → write_sql → check_sql run in the background on the card's exact state; after "yes" each is reused only if the graph's state is identical (sha256), else run live |
| `../semantic/profile.py` | The data profile (real values, date ranges, row counts) built from BigQuery |

`GOVERNANCE.md` is still the single source of truth; edit it as before. If you
**add a table**, also add it to `TABLE_SECTIONS` and `TABLE_BLURBS` in
`governance.py` and to `table_map` in `config.py`, and give it a plain name in
`TABLE_PLAIN` in `plain.py` (otherwise users see a generated one).

## Knowing the data (grounding and verification)

A small model does not know which values exist, so it writes plausible but
wrong filters: `state_name = 'North East'`, `facility_type_name = 'AIIMS'`,
`payment_status = 'Pending'` (missing `'PENDING'`). Rather than a prompt rule per
case, the pipeline reads the data itself and checks the model against it.

**1. Data profile** (`app/semantic/profile.py`). Built automatically from the
live schema: row counts, min/max of every date column, every value (with counts)
of every text column with ≤ 200 distinct values; bigger text columns (facility
names, ids) are searched live when needed. Cached in `DATA_PROFILE_PATH`, rebuilt
after `DATA_PROFILE_MAX_AGE_HOURS` or when the dataset changes, warmed at
startup (~30 s on the sample). **Nothing is hand-listed**, so it follows the full
production tables without code changes. On large tables, the build scans each
text column once a day — budget for it under `BQ_MAX_BYTES_BILLED`.

**2. Grounding** (`ground` step). Words in the question are matched to real
values (case-, plural- and spelling-tolerant) and to code meanings parsed from
the `GOVERNANCE.md` §11 glossary (`'d'` (Doctor), `'G'` = Government — edit the
doc, not code). One model call then *chooses* from those real values: a region
becomes its member states, "pending" becomes every stored spelling. Code verifies
every choice. Then it asks only when the data leaves it unsure:
- a value that doesn't exist → "Did you mean …?" with the closest real values;
- a place that is both a region and a district ("north east" is also a Delhi
  district) → "the region or the district?";
- a place the model skipped → its member states, from `GOVERNANCE.md` §11
  "Standard regions" when listed there, else a focused "which states make up
  X?" call; disputed membership → the user picks a definition;
- a new question that names nothing measurable ("show me the usage in Bihar")
  → "which measure?";
- a count over a table whose rows repeat an entity (link rows vs distinct
  facilities, read from the profile) → "every link, or each facility once?",
  unless the user already said which.
Questions the *model* writes are checked too: one the question or the data
already settles (how many rows to show, rows vs unique where rows don't repeat,
the meaning of a phrase already matched to a stored value, "which period?" with
no vague time word) is dropped. Questions from the data are always kept.
Verified mappings go to plan/SQL as exact filters and appear on the confirm card
under **Matched to data**, so the user can correct them.

**3. Verification** (`check_sql` / `run_query`). First, mechanical mistakes are
repaired in code (`sql_fix.py`); then:
- a period resolved in code (`time_resolver.py`, anchored to the data's end when
  the user says "of data" or the data is stale) must be used with its exact
  dates, never `CURRENT_DATE()`;
- every string literal compared with a column must be stored in that column;
- a date filter on a question that names no time is removed;
- in an aggregate query, every joined table that isn't the measure source must
  be unique on its join keys (checked once per table/keys and cached);
- every grounded filter must be applied exactly (if the chosen table can't
  hold it, the plan gets the table that can) and not widened with other values,
  and a categorical filter that neither the grounding nor the user's words
  support is removed;
- `COUNT(*)` on a table whose rows are already aggregates is replaced by the
  measure the governance names (`SUM(facility_count)`);
- "how many …?" with no breakdown asked returns one total, not `GROUP BY` rows;
- an inner join that keeps few of the driving table's keys is repaired when it
  only fetches columns the table already has (e.g. a facility name), and noted
  in the answer when it is needed;
- no data → each condition is tested on its own, and the finding goes to the
  repair step and, if it stands, to the user;
- after running, a share outside 0–100% (or exactly 100% for one place, asked
  once) sends the query back for repair.

Each repair attempt sees every rejected query of the turn and why; a repeated
problem asks for a fresh query following `prompts.SQL_PATTERNS`. When all
attempts (`SQL_MAX_ATTEMPTS`, default 4) fail, the user is told why in plain
words.

The reasons behind each rule, the failures that led to them and the eval
results are in **[`intelligence-playbook.md`](intelligence-playbook.md)**.

## Streaming API

`POST /chat/stream` (Bearer token), body is one of:

```json
{"message": "Scan & Share by state", "session_id": null}
{"session_id": "…", "resume": {"answers": [{"question": "…", "answer": "…"}], "note": "…"}}
{"session_id": "…", "resume": {"confirmed": true}}
{"session_id": "…", "resume": {"confirmed": false, "correction": "only government facilities"}}
```

The response is `text/event-stream`. Events arrive in this order:

- `session`: `{session_id}`, always first.
- `step`: `{id, label, status: running|done|error, detail?, items?}`. The same
  `id` updates in place. Ids are `<stage>` or `<stage>-<attempt>` (`sql-2`),
  with `-r<n>` after a late question; the UI lists only the steps so far,
  never those still to come. Labels, details and
  items are already in plain language (`plain.py`).
- Then exactly one of:
  - `clarify` (`{message, questions[], interpretation}`) or `confirm`
    (`{interpretation, restatement}`): the turn paused for the user.
  - `result`: the final answer, the same fields as `/chat/message` plus
    `interpretation` and `plan`.
  - `error`.
- `done`, always last.

A `: ping` comment is sent every 15 s so proxies keep the connection open.

`GET /chat/stream/session/{id}` returns the history and any pending pause
(for example, after a page reload).

Endpoints used next to an answer (none of them change how answers are made):
- `POST /feedback` `{query_id, rating: up|down, reason?}`: 👍/👎 on your own
  answer. Every `result` from an interactive turn carries `query_id`.
  `GET /feedback` is admin-only.
- `POST /chat/compare` `{query_id}`: the previous-period figure for a
  one-number answer, or `{available: false}` when the comparison would not be
  like-for-like (`app/chat/compare.py`).
- `POST /chat/page` `{query_id, offset}`: the next page (100 rows) of your own
  list answer cut at the guardrail cap; refuses non-list answers and stops at
  `GUARD_MAX_PAGED_ROWS` (`app/chat/paging.py`).
- `POST /chat/page` `{query_id, offset}`: the next page ("Next 100 rows") of
  your own list answer cut at the guardrail cap; refuses non-list answers and
  stops at `GUARD_MAX_PAGED_ROWS` (`app/chat/paging.py`).
- `GET /meta/places`: state and district names for suggestions (states only
  for viewers).

A new `message` sent while a turn is paused starts a fresh turn. The paused
question is kept in history, so a typed reply such as "by active links" is
still understood in context.

## Configuration (`backend/.env`)

| Variable | Default | Purpose |
|---|---|---|
| `OPENAI_BASE_URL` | *(empty = OpenAI)* | Any OpenAI-compatible server: vLLM, LM Studio, Ollama |
| `OPENAI_MODEL` | `gpt-4.1` | Model id as the server names it |
| `LLM_JSON_MODE` | `auto` | `json_object` (OpenAI/vLLM), `json_schema` (LM Studio/vLLM structured outputs), `none` (plain text + extraction) |
| `LLM_MERGE_SYSTEM_PROMPT` | `false` | `true` if the chat template has no system role (also detected automatically) |
| `LLM_REASONING_EFFORT` | *(not sent)* | e.g. `none` keeps Gemma 4's thinking off on LM Studio (thinking is ~8x slower and not needed). Dropped automatically if the server rejects it |
| `LLM_EXTRA_BODY` | *(empty)* | JSON merged into every request for server-specific options, e.g. vLLM `{"chat_template_kwargs": {...}}` |
| `LLM_TEMPERATURE` / `LLM_MAX_TOKENS` / `LLM_TIMEOUT_SECONDS` | `0.1` / server default / `180` | Generation settings |
| `CLARIFY_CONFIRM` | `always` | `always`, `when_clarified` (only after questions were asked), or `never` |
| `CLARIFY_MAX_ROUNDS` | `2` | Rounds of clarifying questions before confirming |
| `CLARIFY_REASONING` | `true` | The `reason` step: list the readings, ask when they give different numbers |
| `CLARIFY_LATE_MAX_ROUNDS` | `2` | Questions allowed after confirmation (planning doubt, rescue after failed attempts) |
| `BQ_MAX_RESULT_ROWS` / `GUARD_MAX_LIST_ROWS` / `GUARD_MAX_MESSAGE_CHARS` | `2000` / `100` / `1000` | Guardrail limits (`docs/guardrails.md`) |
| `PRECOMPUTE_ON_CONFIRM` | `true` | Work ahead while the confirm card waits (`graph/speculate.py`) |
| `LLM_CACHE` | `true` | Reuse model replies for an identical prompt from a turn that ended with an answer (`nl_to_sql/llm_cache.py`); the query always runs live |
| `LLM_CACHE_PATH` / `LLM_CACHE_TTL_HOURS` | `llm_cache.sqlite` / `168` | Where replies are kept; how long (a data-profile rebuild also starts afresh) |
| `LLM_THINKING_STEPS` | `reason,rescue` | Steps that switch on the model's own thinking mode |
| `LLM_THINKING_BODY` | `{"chat_template_kwargs": {"enable_thinking": true}}` | Fields that switch thinking on (vLLM/SGLang + Gemma 4 / Qwen3); LM Studio: `{"reasoning_effort": "high"}` |
| `SQL_MAX_ATTEMPTS` | `3` | Write → check/run → repair attempts |
| `GRAPH_CHECKPOINT_DB` | `graph_state.sqlite` | Where paused/finished turns are stored |
| `DATA_PROFILE_PATH` | `data_profile.json` | Cache of the data profile |
| `DATA_PROFILE_MAX_AGE_HOURS` | `24` | Rebuild the profile after this many hours |

The JSON handling tolerates small-model habits: it extracts JSON from prose,
code fences, `<think>` blocks and Gemma 4 thought channels
(`<|channel>thought … <channel|>`), removes trailing commas, and retries once
with a stricter instruction.

**Servers differ in which request fields they accept; the client adapts.** When
the server rejects a field (HTTP 400/422 naming it), the client changes the
request, retries, and remembers it for later calls (logged once as a warning):

| Rejected | What the client does |
|---|---|
| `reasoning_effort` | stops sending it |
| `response_format` | steps down: `json_schema` → `json_object` → plain text + extraction |
| `temperature` | stops sending it (OpenAI o-series / GPT-5, detected up front too) |
| `max_tokens` | sends `max_completion_tokens` instead |
| system role | merges the system prompt into the user turn (Gemma 3 templates) |
| `LLM_EXTRA_BODY` fields | stops sending them |

A context-window error is not retried: it fails with "serve the model with a
larger context". Errors that don't name a field (wrong model id, auth) are
raised as they are.

### Running on Gemma 4 (26B and its family)

The pipeline was built and evaluated on Gemma 4 E4B, the smallest of the family
(results in [`intelligence-playbook.md`](intelligence-playbook.md)); the 26B
(a mixture-of-experts model with about 4B active parameters, so similar speed per token) and
31B use the same chat format and the same client paths.

| Server | Settings |
|---|---|
| **vLLM** | `OPENAI_BASE_URL=http://<host>:8000/v1`, `OPENAI_MODEL=<served model name>`, `OPENAI_API_KEY=<anything>`. Start vLLM with `--max-model-len 16384` or more. `LLM_JSON_MODE=auto` uses vLLM's structured outputs (`json_schema`). |
| **Ollama** | `OPENAI_BASE_URL=http://<host>:11434/v1`, `OPENAI_MODEL=<tag, e.g. gemma4:26b>`. Set the context to at least 16k (`OLLAMA_CONTEXT_LENGTH=16384` or `num_ctx`); Ollama's default is smaller and the SQL prompts would be cut off. |
| **LM Studio** | `OPENAI_BASE_URL=http://<host>:1234/v1`, load with `-c 16384`, `LLM_REASONING_EFFORT=none`. |

- **Thinking: off by default, on for the reasoning steps.** Most steps run
  without thinking (it makes each call several times slower). The `reason` and
  `rescue` steps — the ones that decide whether to ask the user — switch it on
  per request with `LLM_THINKING_BODY` (vLLM/SGLang:
  `{"chat_template_kwargs": {"enable_thinking": true}}`; LM Studio:
  `{"reasoning_effort": "high"}`). Set `LLM_THINKING_STEPS=` (empty) to turn it
  off everywhere. If your server's template turns thinking on for every call,
  switch it off globally with `LLM_EXTRA_BODY`; the per-step body overrides it.
  Thought output never breaks parsing.
- **Leave `LLM_TEMPERATURE` at `0.1`.** Gemma's general-purpose sampling
  suggestion (1.0) is for open-ended chat; this tool needs repeatable JSON.
- **System role:** Gemma 4 supports it natively. A Gemma 3 template that
  rejects it is detected and handled automatically.
- **After switching models, run both evals** against the new server:
  `scripts/hard_eval.py` and `scripts/ambiguity_eval.py`.

## Deployment requirements

1. **No response buffering on `/chat/stream`.** Without this, users see nothing
   until the whole answer is ready. Ready-made configs:
   - nginx: `deploy/nginx.conf.example` (`proxy_buffering off`)
   - Caddy: `deploy/Caddyfile` (`flush_interval -1`)
   - IIS/ARR: note in `deploy/web.config` (`responseBufferLimit="0"`)
2. **Proxy read timeout ≥ 300 s.** A turn makes 4–6 model calls, and keep-alive
   pings arrive every 15 s.
3. **Persistent, writable `GRAPH_CHECKPOINT_DB`.** SQLite suits a single server.
   For several backend servers behind a load balancer, switch to LangGraph's
   Postgres checkpointer (`langgraph-checkpoint-postgres`) in
   `builder.get_chat_graph()`.

## Running it locally (small model)

```bash
# 1. Model server: LM Studio on port 1235 with Gemma 4 E4B, 16k context
~/.lmstudio/bin/lms server start --port 1235
~/.lmstudio/bin/lms load google/gemma-4-e4b --context-length 16384 --parallel 1 -y
curl -s http://localhost:1235/v1/models          # must list google/gemma-4-e4b
# backend/.env: OPENAI_BASE_URL=http://localhost:1235/v1, OPENAI_MODEL=google/gemma-4-e4b,
#               OPENAI_API_KEY=any-non-empty-string, LLM_REASONING_EFFORT=none
#               (LM Studio ignores chat_template_kwargs)
# 2. Backend and frontend
cd backend && .venv/bin/uvicorn app.main:app --port 8000
cd frontend && npm run dev                        # http://localhost:5173 (proxies SSE)
```

Always load with `--parallel 1`: LM Studio's default of 4 parallel slots
splits the context between them (16k → ~4k each), and the SQL step's prompt
then fails with "Context size has been exceeded" while the earlier, smaller
steps still work. `lms ps` must show CONTEXT 16384 and PARALLEL 1.

If every answer suddenly fails in 0–3 seconds with "Connection error", the
model server has stopped (it happened once mid-eval): restart it and reload the
model with the two `lms` commands above. Eval results from such a run are not
real scores.

## Speed: where the time goes

Measured on a MacBook with Gemma 4 E4B in LM Studio, for "Bihar mein kitne ABHA
banaye gaye?" (machine time only; the confirm card adds the user's own time):

| Step | Time | Prompt |
|---|---|---|
| ground (model) | ~2 s | ~2.4k tokens |
| understand (model) | ~4 s | ~2.9k |
| reason (model) | ~7–8 s | ~3.1k |
| plan (model) | ~5 s | ~3.0k |
| write_sql (model) | ~7 s | ~4.4k |
| check + run (BigQuery) | ~1 s (was ~4.7 s) | — |
| **total** | **~25 s** (was ~31 s) | |

Model output is short (80–200 tokens); most model time is reading the prompt,
five times in a row. Multi-row answers add one `analyze` call; each retry adds a
`write_sql` call.

Done so far:
- **BigQuery warm-up at startup** (`main.py`): a fresh process's first query took
  ~12 s; it now happens before the first user question.
- **Checks in parallel** (`nodes._check_sql`): the data checks, the dry run and
  the join check start at once; results are read in the old priority order, so
  the problem reported first is unchanged.
- **Persistent probe cache** (`semantic/probe_cache.py`,
  `data_profile.probes.json`): answers to "is this table unique on these
  columns?" / "does this code determine that name?" (~0.6 s each) survive
  restarts and are dropped when the data profile is rebuilt.

- **Work ahead while the confirm card waits** (`graph/speculate.py`,
  `PRECOMPUTE_ON_CONFIRM`). When the card appears, plan → write_sql →
  check_sql (with their repair loop) start in a background thread on a copy of
  the card's state with confirmed=True, running the same node functions with
  the same routing. After the click, each of those graph nodes takes the
  recorded step only if it is the same node and the state the graph hands it
  hashes identically (sha256 of the whole state) to the state the background
  run used; its progress events are replayed. Anything else — a correction, a
  different role, a new message, a background error — drops the work and the
  node runs live. Same steps, same inputs, so the same answer; only the timing
  moves into the user's reading time. Measured: the answer arrives ~2 s after
  the click instead of ~14 s (if the user reads for ≥ ~14 s). Keyed by the
  graph thread (user + session) and in-process only: a resume landing on
  another worker runs live. On LM Studio (one slot), a correction typed while
  a background call is in flight waits for that call (a few seconds); vLLM
  serves both at once.
- **Reuse of model replies for repeated questions** (`nl_to_sql/llm_cache.py`,
  `LLM_CACHE`). A step's reply is reused only for the same model, server,
  temperature, thinking settings, system prompt, user prompt, output schema
  and data-profile build — i.e. when the model would see exactly the same
  thing. The SQL checks, the BigQuery query and the analysis of its rows
  always run live, so numbers are current. Replies are written only when the
  turn ends with an answer (a failed turn leaves nothing), the same question
  asked again in the same session bypasses the cache (often a sign of doubt),
  and a data refresh (profile rebuild) starts afresh. Evals turn it off so
  their repeated runs measure the model.
- **LM Studio settings:** checked; the model was already fully on the Mac's
  GPU (`--gpu max` measured the same), and flash attention is not exposed by
  `lms`. Nothing to gain here.

Tried and dropped: **reordering prompts so steps share an identical opening**
(data/rules block first, step instructions after) for the server's prompt
cache. No gain on LM Studio: Gemma uses sliding-window attention, and llama.cpp
then reuses a cached prompt only when the new one matches until close to its
end, while our steps differ in their last 600–1,000 tokens (measured: 29.7 s
vs 30.0 s). It might help on vLLM, but it was not kept as a production-only
option. Two prompts that differ only near the end (a retry of the same step)
are reused locally: ~0.2 s instead of ~2 s.

Further levers, not done: show the result table before the written insights;
merge steps (understand + reason, plan + write_sql) only if both evals hold;
cache answers to repeated questions until the next data refresh. Skipping the
confirm card for clear questions (`CLARIFY_CONFIRM=when_clarified`) is
available but was declined: the product keeps the confirmation.

Production on a GPU with vLLM reads prompts far faster than a laptop; time it
there with the same per-step breakdown before judging speed.

## Testing

```bash
cd backend && .venv/bin/python -m pytest -q        # includes tests/test_graph.py (offline)
cd frontend && npm test
# Live eval against the configured model; compare pipelines on the same model:
cd backend && .venv/bin/python scripts/eval_model.py                    # original pipeline
cd backend && .venv/bin/python scripts/eval_model.py --pipeline graph   # graph (confirm off)
# Hard questions (regions, codes, spellings, Hindi, double counting), scored
# against reference queries computed live on BigQuery:
cd backend && .venv/bin/python scripts/hard_eval.py            # or: hard_eval.py region
# …with the confirm card read for 15 s (reports time from "yes" to the answer):
cd backend && HARD_EVAL_READ_SECONDS=15 .venv/bin/python scripts/hard_eval.py
# …a quick check on 13 questions, one or two of every type (~10 min instead of ~20):
cd backend && HARD_EVAL_READ_SECONDS=15 .venv/bin/python scripts/hard_eval.py \
  "region-northeast-hinglish,misspelling-odisha,hindi-bihar,coded-government,case-successful-amount,date-datetime-may,fanout-abha-by-state,top-bridge-links,clarify-top-facilities,scope-budget,complex-share-threshold,complex-growth-months,complex-districts-share"
# …with reply reuse on (run twice: the second run should be identical and fast):
cd backend && HARD_EVAL_LLM_CACHE=1 LLM_CACHE_PATH=/tmp/evalcache.sqlite .venv/bin/python scripts/hard_eval.py
# Asks when it should, stays quiet when it should (each question 3 runs):
cd backend && .venv/bin/python scripts/ambiguity_eval.py       # or: --runs 1, or an id filter
```

Latest results on Gemma 4 E4B (local): accuracy **27/27** (13/13 on the
confirm-mode subset with work-ahead on: median 7 s from
click to answer); ask recall **53/54**, relevance **53/53**, quiet rate
**50/51** (38 questions × 3 runs).
Full history and what each change fixed: `intelligence-playbook.md`, Principle 7.
