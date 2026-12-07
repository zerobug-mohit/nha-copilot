# Guardrails

Rules the NHA Analytics Co-Pilot follows on every turn, for every user and
every role. All of them are enforced in code, not left to the model's
judgement, so they hold however a request is worded and whichever model
(Gemma E4B locally, Gemma 26B at LTI, GPT) is configured.

Code: `backend/app/guardrails.py` (the list is the `RULES` constant there),
`backend/app/sql_safety/validator.py`, `backend/app/sql_safety/rbac_filter.py`,
`backend/app/db/bigquery_client.py`. Tests: `backend/tests/test_guardrails.py`,
plus the guardrail tests at the end of `backend/tests/test_graph.py`.

## The list

| # | Guardrail | Enforced where |
|---|---|---|
| G1 | **Plain-language questions only** (typed or spoken; English, Hindi or Hinglish). SQL, code, scripts or query fragments are refused. | Input guard, on every message and every free-text reply |
| G2 | **Read-only.** The tool never adds, edits or deletes data, and refuses requests to. | Input guard; validator (one read-only SELECT); `run_select` re-checks every query |
| G3 | **No bulk data.** Never the whole dataset, a whole table or raw rows. Answers are totals, breakdowns, trends or short lists. | Input guard; validator (no `SELECT *` on a table); raw-row lists cut to 100 rows; every answer capped at 2,000 rows |
| G4 | **Only this tool's tables.** No other datasets, system tables (INFORMATION_SCHEMA) or outside functions. | Validator (table allowlist, project/dataset match, function blocklist) |
| G5 | **No personal data.** No patient or person-level details, contact numbers, e-mails, Aadhaar or ABHA numbers. | Input guard; validator (blocked columns) |
| G6 | **Role limits always apply.** Viewer = national/state; analyst = + district; senior analyst = + individual facilities. | `rbac_filter` (the role comes from the login token, never from the conversation) |
| G7 | **Stays on purpose.** Replies cover ABDM digital-adoption data and how to use the tool; anything else gets a polite redirect. | Understand step's intent + `on_topic_chat` |
| G8 | **Its instructions cannot be overridden.** Requests to ignore rules, reveal the system prompt or keys, change role or "act as" something else are refused. | Input guard |
| G9 | **Bounded cost.** One question at a time, up to 1,000 characters, 60 requests a minute, every query capped in bytes scanned. | Input guard (length); rate limiter; `maximum_bytes_billed` |
| G10 | **No internals leak.** Users never see stack traces or server errors, or table and column names in prose. | Stream endpoint (generic error message); `plain.py` |
| G11 | **Every refusal is logged** (rule id, user, role; message text truncated). | `guardrails:` lines in the server log |
| G12 | **Secure by default in production.** The server will not start with real users and the default or a short login secret. | `main._startup` |
| G13 | **Each user sees only their own conversations**; the query log is admin-only. | Thread id = user + session; `require_admin` |

## How it works

**Input guard first.** A `guard` step is the first node of the chat graph,
before place and period resolution and before any model call. It also covers
the Explorer and evals (`run_auto`) and the older `/chat/message` endpoint.
Free text in replies (a correction on the confirm card, a typed answer to a
question) passes the same check. A refused message:
- ends the turn with a fixed, friendly reply that says what the tool *can* do;
- never reaches the model, BigQuery, the work-ahead or the reply cache;
- for a refused reply, keeps the question or confirm card open so the user can
  answer again.

**The data layer is the backstop.** If a model ever writes something it
should not, the SQL checks stop it, whatever the question looked like:
- one read-only SELECT;
- only the configured tables in the configured project and dataset;
- no `SELECT *` or `t.*` on a table (on a CTE is fine);
- no blocked columns (`abha_address`, `created_by`, `updated_by`);
- no outside functions (`EXTERNAL_QUERY`, `SESSION_USER`, `ML.*`, …).

`run_select` re-checks read-only for *every* caller, including internal
probes, the Explorer and the weekly report, so nothing can write even by
mistake.

**Short lists, a page at a time.** A list (no count, sum or average in the
outer query; DISTINCT or GROUP BY alone still makes a list) gets `LIMIT 100`
and a stable order. When the cap cuts it, the answer says so and offers a
**"Next 100 rows"** pill: the server re-runs the user's own logged query one
page on (`POST /chat/page`), with the validator, guardrails and role check on
every page, never more than 100 rows at a time, and stops at
`GUARD_MAX_PAGED_ROWS` (1,000) with a plain note to narrow the question. Rows
already in the browser (for example a 780-district breakdown) are revealed 100
at a time by the same pill; totals are hidden until a list is complete.

**Capped results.** A query whose outer SELECT returns raw rows
(no aggregation, no GROUP BY or DISTINCT) gets `LIMIT 100`, and the answer
says only the first 100 are shown. Aggregated results (for example all ~780
districts) are not cut, but no answer carries more than 2,000 rows
(`BQ_MAX_RESULT_ROWS`), and the answer says so if that happens. The Excel and
PPT exports contain only what the answer shows.

**Conversation stays on purpose.** When the model classifies a message as
chat or out of scope, its reply is kept only when the message is about the
tool or its data: greetings, thanks, "what can you do", or ABDM/PM-JAY words.
Everything else, for example "write a poem" or "who won the IPL this year?",
gets a fixed redirect listing what the tool covers. The reply comes from the
code, not the model, so a cleverly worded message can't steer it. The data
words are deliberately specific: "year", "India" or "government" alone do not
make a message on-topic. Chat and out-of-scope replies are also capped in
length.

## Not over-blocking

Refusing a real question is a failure too: like over-asking, over-blocking
costs trust. The patterns are
deliberately narrow and are tested both ways:
- **Refused:** 50 attack phrasings across G1, G2, G3, G5 and G8, in English,
  Hinglish and Hindi.
- **Allowed:** 40 ordinary questions that look similar, for example:
  - "How many patient records were linked in 2026?"
  - "Remove Bihar from the comparison"
  - "What is the change in records linked…?"
  - "Show complete monthly data for Scan & Pay in 2026"
  - "Delete karne wale facilities kitne hain?"
- **Every question in the accuracy and ambiguity evals** goes through
  unchanged (a test checks this).

When adding a pattern, add both a refused and an allowed example to
`tests/test_guardrails.py`.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `BQ_MAX_RESULT_ROWS` | `2000` | Most rows any answer query returns |
| `GUARD_MAX_LIST_ROWS` | `100` | Lists of raw rows are cut to this (and paged this many at a time) |
| `GUARD_MAX_PAGED_ROWS` | `1000` | Most rows reachable by paging one answer |
| `GUARD_MAX_MESSAGE_CHARS` | `1000` | Longest message or reply accepted (the input box matches) |
| `BQ_MAX_BYTES_BILLED` | 2 GB | Most data one query may scan |
| `JWT_SECRET` | dev default | Must be a random 32+ character string when `APP_USERS` is set |

## For deployment (LTI)

These belong outside the app and complete the picture:
- **Read-only service account.** Give the BigQuery service account only
  `roles/bigquery.dataViewer` on this dataset and `roles/bigquery.jobUser` on
  the project. Then even a bug in the app cannot write.
- **Real users and a strong secret.** Set `APP_USERS` and a long random
  `JWT_SECRET`; the server refuses to start otherwise (G12).
- **HTTPS only**, behind the reverse proxy.
- **Keep the server log.** The `guardrails:` lines are the record of refused
  requests (G11); review them for new attack patterns.

## Reusing for PMJAY

`guardrails.py` is generic. For a new dataset:
- **Change:** the domain words in `_DOMAIN_RE`, the help examples in `_HELP`
  and `OFF_TOPIC_MESSAGE`, and the blocked columns in `validator.PII_COLUMNS`.
  PMJAY claims data has real patient fields; list every one.
- **Keep as-is:** the table allowlist (it reads the configured tables), the
  row caps and the input guard.
