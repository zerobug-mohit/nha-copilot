# Making a data co-pilot intelligent: the playbook

**Audience:** engineers extending this co-pilot or building a similar
"ask your data in plain language" tool, especially on a small or self-hosted
model. This file collects every design rule that measurably improved the tool,
the failure that led to each, and how to measure it, so a new build can start
from here instead of rediscovering them.

How the pipeline is wired, configured and deployed is in
[`langgraph-pipeline.md`](langgraph-pipeline.md). This file is about *why it
behaves well*.

## The goal

A good analyst does three things a weak co-pilot does not:

1. **Asks when the answer depends on it** — "Aurangabad in Bihar or in
   Maharashtra?", "top by which measure?", "count every link, or each facility once?".
2. **Stays quiet when the question is clear** — "How many ABHA IDs were created in
   Bihar?" goes straight to the answer (after one confirmation).
3. **Never silently guesses** — a wrong filter that returns a plausible number is
   the worst outcome; it is worse than asking and worse than an honest "no data".

Every rule below serves one of these. They are written to be general: none of
them names a specific question, and each was kept only if it fixed a class of
failures without breaking the evals.

## Principle 1 — Know the data before interpreting the question

The model does not know which values exist. Left alone it writes
`state_name = 'North East'`, `facility_type_name = 'AIIMS'`,
`payment_status = 'Pending'` (the data has `'PENDING'`), `hpr_type = 'Doctor'`
(the data has `'d'`).

- **Profile the data automatically** (`app/semantic/profile.py`): row counts,
  date ranges, every value with counts for text columns with ≤ 200 distinct
  values; larger columns (names, ids) are searched live. Nothing is hand-listed,
  so the same code works on the full production tables. Cached daily.
- **Ground before understanding.** The `ground` step runs *before* the
  `understand` step, so the interpretation and the confirm card are built on what
  the user's words mean in this database.
- **Code meanings come from the governance doc** (the §11 glossary:
  `'d'` (Doctor), `'G'` = Government) — parsed, not re-typed in code.

## Principle 2 — The model chooses, code verifies

Small models are good at picking from a list and bad at recalling facts. So:

- **Candidates first, then one choice.** Code proposes real values for each
  phrase (exact, singular/plural, word form, contains, fuzzy, glossary meaning);
  the model chooses among them. It never invents a value.
- **Word forms are matches.** "successful" = `'SUCCESS'`, "failed" =
  `'FAILED'`/`'FAILURE'`/`'FAIL'` (every stored spelling). Without this the SQL
  step guessed the status value; with it, the filter is exact and verified.
- **Evidence rules** (`grounding.verify`), each from a real failure:

| Rule | Failure it prevents |
|---|---|
| The phrase must appear in the user's own text | Model invented "pharmacists" for "pharmacies", "Prescriptions" → `'PHR App'` |
| The value must relate to the phrase (text, glossary meaning, or candidate) | "AIIMS" → `ownership = 'Government'` (world knowledge, not data) |
| An exact stored value beats the model's guess | Phrase *is* a stored value but the model chose a weaker one |
| Measure words are never filters | "prescriptions linked" filtered on a status column |
| Same phrase stored in several columns → "apply exactly ONE" alternatives | "active" = `linked_facility.active 't'` *and* `bridge.status 'ACTIVE'` |
| A filter keeping ≥ 97% of rows is dropped | No-op filters that only add risk |
| "All states" is a breakdown, not a filter | 36-state IN lists |
| Swapped fields are repaired (`"text": "t.col", "column": "d"`) | A broken duplicate entry turned a correct match into "did you mean…?" |
| A phrase already grounded is never asked about | Same as above |
| Column names used as the "mention" are mapped back to the user's phrase | Alternatives failed to merge |
| **Evidence the model dropped is added back**: glossary codes and exact / word-form stored values found in the user's words become filters even if the model skipped them | "pending" was sometimes left unmapped, and the SQL then chose its own status values |
| **Every restriction is accounted for**: each word restricting a count ("how many *Ayush wellness spa* facilities") is matched to the data, a resolved place, grounded by word form, or asked about | The model mapped the phrase to a column name, the evidence rule dropped it, and the tool would have counted *all* facilities — a silent guess |

- **Places get the same treatment**: a region defined in the governance doc
  (§11 "Standard regions", e.g. North East = 8 states) is used as written; any
  other region expands via a focused call; disputed membership becomes a choice; the longest place match
  wins; compass-word district names ("North East", "South" in Delhi) without
  their state are *uncertain*, not resolved.

**The interpretation is verified too.** If the interpretation's metric
measures a table that cannot hold a grounded value, the understand step is
re-run once with the data fact ("the user's word “pharmacies” is
`facility_type_name = 'Pharmacy'` in facility_registry — count rows of that
table; the professionals registry holds no such value"). Found when removing an
unnecessary question exposed the model's own reading: "how many pharmacies are
registered" → "registered" → professionals registry → pharmacists. A vague
"re-read the question" hint did not work; naming the table, the column and what
to count did.

## Principle 3 — Questions come from evidence; the model's questions are checked

Asking is good only when it is about the right thing. Two sources:

**Data-derived questions (always kept):**
- a value that doesn't exist → "Did you mean …?" with the closest real values;
- a place name shared by several districts → which one;
- a phrase that is both a region and a district → "the region or the district?";
- **grain**: a count over a table with no measure column whose entity id repeats
  (linked_facility: 187,388 rows, 143,894 facilities) → "every link, or each
  facility once?", unless the user already said ("distinct", "unique"…).

**Model-written questions (checked by `grounding.settled`)** — dropped when the
question or the data already settles them:
1. how many rows to show ("top 10 or all states?") — the default is top 10, and
   "the most" means one;
2. rows vs unique — only the data can say whether that reading exists;
3. the meaning of a phrase grounding already matched to an exact stored value,
   when the user also said what is counted ("pharmacies" = `'Pharmacy'`);
4. "number or amount?" when the user said "how many";
5. an offer to add a filter the user never mentioned ("all facilities, or only
   government?") — no filter is the default;
6. "which period?" when no vague time word was used — the default is the full
   data window;
7. any measure question on "how many <thing the data names>" — the user already
   said what to count (found when Gemma asked whether ABHA IDs were "created by
   facilities or by health professionals"; the data's own rows-vs-entities
   question is separate and still asked);
8. "broken down, or a single total?" on "how many" with no breakdown word —
   one total is the default (the same rule the SQL check enforces).

Questions about the *measure* ("top by what?", "usage of which product?",
"compare on what?") and vague time ("recently") are left to the model — that is
where its judgement is good.

## Principle 4 — Deterministic backstops for what small models forget

Prompt rules are followed most of the time, not all of the time. Anything that
must always happen is code: ambiguous places are always asked in round one; the
grain question is computed from the profile; geography completeness is checked
(a place the user named must end up resolved, grounded or asked); a new question
that names nothing measurable ("show me the usage in Bihar") always asks which
measure — the model noticed only 1 time in 3; safety, PII, role access and
execution never depend on the model.

**Decisions that depend on the data are made by code.** "North East" is both a
region and a Delhi district. The question "region or district?" used to depend
on the grounding model mapping the place badly; once the region came from the
governance doc, the model's mapping was clean and the question silently
disappeared (asked 1 time in 3). Now code decides: when a district with the same
name exists and the user's wording doesn't settle it ("north east *states*" →
region, "*district*"/"*Delhi*" → district), the question is always asked.
Lesson: fixing one step can remove the accident another step relied on —
re-run the ambiguity eval after accuracy fixes, not only the other way round.

**Facts belong in the governance doc, not in the model's memory.** Region
membership was the last thing left to the model's knowledge, and Gemma left
Sikkim out of "North East" in some runs. Official groupings now live in
`GOVERNANCE.md` §11 next to the code meanings; only regions not listed there
are expanded by the model (and shown on the confirm card).

## Principle 5 — Verify the SQL against the data, not just the syntax

`check_sql` runs data checks before the query costs anything (`sql_verify.py`):

| Check | Failure it caught |
|---|---|
| Every literal compared with a column is stored in that column (live lookup for big columns) | `'Pending'` vs `'PENDING'` |
| No date filter when the question names no time | Invented "last 30 days" |
| Fan-out: joined non-measure tables must be unique on the join keys | Double-counted totals |
| Every grounded filter applied; the plan gets the table that can hold it | Filter silently dropped |
| **No invented breakdown**: "how many …?" with no breakdown word (by, per, each, -wise, which, top, monthly, har, प्रति…) must return one total, not `GROUP BY` rows | "north east states mein kitne ABHA bane?" returned one row per state (the model read "states" as "per state"); the answer had the right data in the wrong shape |
| **A grounded filter is not widened**: on a grounded column every compared value must be a grounded value | "pending" became `IN ('PENDING','FAIL','FAILURE')` — 6,942 instead of 1,520. This, not row counting, was the real cause of the flaky pending-payments case |
| Categorical filters nobody asked for are removed | Model added `status = 'SUCCESS'` |
| **Right measure**: `COUNT(*)` on a table whose rows are already aggregates is replaced by the governance measure (`SUM(facility_count)`); `COUNT(DISTINCT id)` for entities stays | "pending payments" counted 6,942 rows instead of 1,520 transactions. The measures are read from the governance table descriptions, not column names (facility_registry has `registered_count` but facilities are `COUNT(DISTINCT hfr_id)`) |
| **Join coverage**: a redundant join that drops rows is repaired; a needed lossy join gets a caveat | AIIMS: join to an incomplete registry kept 7% of facilities, though the name was already in the table |
| No data → test each condition alone, report which one empties the result | "0" answers that were really bad filters |

An honest answer beats a confident wrong one: empty results say which
condition matched nothing and the data's date range; lossy joins add a "Note:".

## Principle 6 — Show the interpretation

The confirm card shows metric, place, period, breakdown, filters, **Matched to
data** (each phrase → stored value) and **Not found**. A user catches a wrong
mapping in one glance; this is the last line of defence and the cheapest one.

## Principle 7 — Measure both directions, repeatedly

Optimising only "asks when it should" produces a tool that asks about
everything. Optimising only accuracy hides silent guesses. Use both evals, and
run each question several times — a small model varies between runs.

| Eval | What it measures | Command (from `backend/`) |
|---|---|---|
| `scripts/hard_eval.py` | Accuracy on hard questions (regions, codes, spellings, Hindi, double counting, partial names), scored against reference queries computed live | `.venv/bin/python scripts/hard_eval.py [id]` |
| `scripts/ambiguity_eval.py` | **Ask recall** on 12 should-ask questions, **relevance** of what was asked, **quiet rate** on 12 clear questions; lists every unnecessary question | `.venv/bin/python scripts/ambiguity_eval.py [--runs 3] [id]` |

Results on Gemma 4 E4B (a small local model), 9-table sample data:

| Stage | Hard eval | Ask recall | Quiet rate |
|---|---|---|---|
| Graph only (before grounding) | 13/21 | — | — |
| + data profile, grounding, SQL checks | 17/21 | — | — |
| + join coverage, grain question | not run in full (both target cases pass) | 36/36 (100%) | 28/36 (78%) |
| + settled-question check, field repair, restriction coverage, word forms | 18/21 | 36/36 (100%), all relevant | 36/36 (100%) |
| + interpretation check, measure check | 18/21 | 34/36 (94%) | 36/36 (100%) |
| + model-server adaptation (client), governance regions, no widened filters, evidence add-back, missing-measure backstop, count settles the measure, no invented breakdown, code-decided region-vs-district | **21/21** | **36/36 (100%), all relevant** | **36/36 (100%)** |

Each eval question runs 3 times; the last row had no miss in any run. Earlier
rows' single misses (e.g. "usage in Bihar" quiet 1 time in 3) were the
patterns the later rules removed: each was traced to its cause (a measure the
model failed to notice, a filter widened with related values, a per-state
breakdown nobody asked for) and fixed by a general rule, not a per-question
patch.

**Removing a question can expose a wrong default.** Suppressing an unnecessary
question means the model's own reading now runs unchallenged, so every
suppression rule must be followed by the accuracy eval. This is how the
pharmacies and pending-payments regressions were found (and fixed by verifying
the interpretation and the measure, not by restoring the question).

When adding a rule: add its unit test (`tests/test_grounding.py`,
`tests/test_sql_verify.py`), then re-run **both** evals. A rule that raises one
score and lowers the other is a per-case patch, not a rule.

## Principle 8 — Adapt to the model server, not the other way round

The tool must run on whatever model the deployer chooses (here Gemma 4 26B on
vLLM or Ollama). Every step therefore makes the same simple call — system
prompt + user prompt in, one JSON object out — and the client
(`app/nl_to_sql/client.py`) adapts to the server instead of assuming one:
- a rejected request field is changed and remembered (reasoning effort, JSON
  mode stepping down `json_schema` → `json_object` → plain text, temperature,
  `max_tokens` → `max_completion_tokens`, the system role, extra body);
- thinking output in any common format (`<think>`, Gemma 4 thought channels,
  a separate reasoning field) is stripped before parsing;
- errors that don't name a field are raised, not guessed around; a context
  overflow says how to fix it.
Verified against a real server by sending settings it rejects on purpose
(LM Studio: `json_object`, an invalid `reasoning_effort`) — both adapted on the
first call. **Then run both evals on the new model**: compatibility is not
quality.

## Small-model habits to design for

Seen repeatedly with Gemma-class models; each has a guard above.
- Swaps JSON fields or puts a column name where the user's phrase belongs.
- Emits a broken duplicate next to a correct item.
- Ignores "do not ask about X" prompt rules some of the time.
- Uses world knowledge as if it were data ("AIIMS is government").
- Invents phrases the user never wrote, then maps them.
- Adds joins "for the name" and filters "for safety" that change the answer.
- Asks how many rows to show, or which period, despite defaults.
- Offers optional filters nobody asked for.
- Drops a phrase it cannot map instead of saying so.
- Widens a correct filter with related values ("pending" + "failed").
- Asks a measure question about something the user already named.
- Recalls well-known facts (region members) inconsistently between runs.

## Checklist for a new build

1. Split the work into small steps (resolve → ground → understand → clarify/confirm
   → plan → SQL → check → run → analyze); give each step only the context it needs.
2. Build an automatic data profile; never hand-list values.
3. Put code meanings in one governance document and parse them.
4. Make the model choose from real values; verify every choice in code.
5. Generate questions from data evidence; check the model's own questions.
6. Keep safety, access control and "must always happen" logic in code.
7. Check SQL against the data (literals, periods, fan-out, joins, coverage) before running it.
8. Answer empty or lossy results honestly.
9. Show the interpretation and the data mappings before running.
10. Keep two evals — accuracy and ask/stay-quiet — and run both on every change.

## Where it lives

| Concern | Code |
|---|---|
| Data profile | `backend/app/semantic/profile.py` |
| Grounding, evidence rules, grain question, settled-question check | `backend/app/graph/grounding.py` |
| Model-server adaptation, JSON extraction | `backend/app/nl_to_sql/client.py` |
| SQL data checks | `backend/app/graph/sql_verify.py` |
| Steps, backstops, routing | `backend/app/graph/nodes.py` |
| Place resolution (longest match, uncertain compass districts) | `backend/app/semantic/geography.py`, `backend/app/nl_to_sql/pipeline.py` |
| Code glossary, standard regions and domain rules | `backend/GOVERNANCE.md` (§11) |
| Evals | `backend/scripts/hard_eval.py`, `backend/scripts/ambiguity_eval.py` |

Not built yet: learning from user corrections (saving confirmed
question → interpretation pairs as examples for later questions).
