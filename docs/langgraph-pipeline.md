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
resolve ─▶ ground ─▶ understand ─┬─ chat / out of scope ─────────────────▶ finish
                                 ├─ unsure ─▶ ask_clarify (PAUSE) ─▶ ground ─▶ understand
                                 └─ clear ──▶ confirm (PAUSE) ─┬─ "not quite" ─▶ ground
                                                               └─ "yes" ─▶ plan
plan ─▶ write_sql ─▶ check_sql ─┬─ ok ─▶ run_query ─┬─ rows ─▶ analyze ─▶ finish
            ▲                   │                   └─ no data (once) ─┐
            └───── repair ──────┴─ error (≤ SQL_MAX_ATTEMPTS) ─────────┘
```

The data comes first: `ground` runs **before** `understand`, so the
interpretation (and the confirm card) is built on what the words mean in this
database, not on a guess the data later contradicts.

| Step | Kind | What it does |
|---|---|---|
| `resolve` | code | Place names → LGD codes, time phrases → date ranges |
| `ground` | LLM + code | Links each restricting phrase to **real stored values** (see "Knowing the data" below); unverifiable phrases become evidence-based questions; runs before `understand` |
| `understand` | LLM | Intent; interpretation (metric, where, period, breakdown, filters); only the ambiguities that change the answer; knows the caller's role |
| `ask_clarify` | pause | Shows up to 3 questions with tappable options; the answers go back to `understand` (max `CLARIFY_MAX_ROUNDS`) |
| `confirm` | pause | "Did I understand correctly?" — *Yes* continues; *Not quite* + a correction goes back to `understand` |
| `plan` | LLM | Picks tables and writes 2–6 plain-language steps (shown to the user) |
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
| `../semantic/profile.py` | The data profile (real values, date ranges, row counts) built from BigQuery |

`GOVERNANCE.md` is still the single source of truth; edit it as before. If you
**add a table**, also add it to `TABLE_SECTIONS` and `TABLE_BLURBS` in
`governance.py` and to `table_map` in `config.py`.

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

**3. Verification** (`check_sql` / `run_query`):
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
  repair step and, if it stands, to the user.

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
  `id` updates in place.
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

- **Keep thinking off.** Gemma 4 thinks only when its system prompt starts with
  a `<|think|>` token, which this tool never sends. If your server's template
  turns thinking on anyway, switch it off there (e.g. via `LLM_EXTRA_BODY`
  with the template option your server documents). Thought output does not
  break parsing, but it makes each of the 4–6 model calls per question several
  times slower.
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
# Asks when it should, stays quiet when it should (each question 3 runs):
cd backend && .venv/bin/python scripts/ambiguity_eval.py       # or: --runs 1, or an id filter
```
