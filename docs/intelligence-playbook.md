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

More rules, added with the reasoning step below (each from a real over-ask or
a real wrongly-dropped question):
9. "which metric?" when the question names what the ranking is measured BY
   ("top 5 states **by Scan & Share** transactions"); not for "top facilities",
   where facilities are what is ranked;
10. "a share of which total?" when the question states it ("1% of **Bihar's
    ABHA IDs**", "% of **total** ABHA IDs");
11. a "which measure?" whose options offer only one product;
12. rule 3 is only about what a phrase *means*: a question about a qualifier,
    base or ranking that merely mentions a matched phrase is kept ("**high**
    payment failures: count or rate?" was being dropped because "failures" was
    matched to `payment_status`);
13. level words ("districts", "state-wise", "facilities") are never asked about
    as missing values; an interpretation that is a default or a ranking ("Top 5
    States (default)") is never looked up as a place;
14. a question in the wrong script (Hindi for an English question) is re-asked
    once in the right language, never shown.

## Principle 3b — Whenever in doubt, ask: a reasoning step and late questions

The first version asked only at the start, and only about what the understand
step happened to notice. Doubt that appeared later — while planning, or after
every query attempt failed — had no way back to the user: the tool guessed or
gave up. The fix is structural (LangGraph), not a prompt rule:

**1. The `reason` node** (after understand, before confirm). The model writes
its reasoning across seven dimensions — measure, scope, period, breakdown,
**comparison base** ("% of what?", "growth vs when?"), **qualifiers** ("low",
"lagging", "good", "high", "active", "performance") and ranking — then lists
every materially different **reading** of the question. Readings that would give
different numbers become a question (most likely option first); defaults
become **assumptions** shown on the confirm card. The disagreement between
readings is the signal, which works even for a small model: E4B found "low
ABHA creation — what counts as low?", "lagging compared with what?", "growing
versus which period?", "good adoption by which yardstick?", "high failures —
count or rate?". Every doubt passes the same `settled()` vetting as other
model questions, so answered or obvious things are not asked.

**2. Late questions** (after confirmation). `plan` may return a `doubt` (a
choice the confirmed request does not settle that changes the numbers); the
pipeline pauses, asks, and plans again with the answer.

**3. The `rescue` node.** When every SQL attempt fails, the model reasons over
the rejected attempts: if the failure comes from something unclear or missing
(which total, which level, a value not in the data), it asks the user and the
pipeline plans again **with a fresh attempt budget**; only a purely technical
failure ends in the honest "could not answer". Late questions have their own
budget (`CLARIFY_LATE_MAX_ROUNDS`, default 2); in auto mode (Explorer, evals
without pauses) doubts never pause.

**3a. Doubt from the data itself.** An empty answer can be evidence that the
question was read wrongly. "States below 20% of total ABHA IDs" once came back
with no states: the model had divided each state's period count by **its own
all-time total**, not by the all-India total for the period. Now, when nothing
passes a threshold on a computed value, the diagnosis reports the range the
value actually takes ("no value is below 20 — the computed values run from 21
to 100"), the re-check prompt says to re-read what the share is OF, and if the
empty answer still stands, `rescue` is asked whether another reading would
change the result, and asks the user if so. A doubt raised by such evidence
skips the "the question already says so" rules (the data has just contradicted
the obvious reading); only the basic checks apply. With nothing to ask, the
honest "none" answer, with the range, is shown. This must hold on **every**
path: the first version only sent the empty result to `rescue` when it came early
enough to be retried, and an empty result on the last allowed attempt fell
straight through to "no matching data" (found by tracing a failing eval run in
which `rescue`, called directly, asked the right question 3 times out of 3).

**3b-extra. The confirm card is the last line of defence, and it works.** In the
same traces, the misreading ("20% of **their own** total") was printed on the
confirm card word for word. An official would correct it there; an eval that
confirms every card blindly cannot. When a confirm-mode eval fails, read the
card's restatement before blaming later steps.

**4. Real thinking where the server has it.** Each reasoning step also reasons
in a JSON field, so it works on any model. Steps listed in
`LLM_THINKING_STEPS` (default `reason,rescue`) additionally switch on the
model's own thinking with `LLM_THINKING_BODY` (default for vLLM/SGLang + Gemma
4: `{"chat_template_kwargs": {"enable_thinking": true}}`; LM Studio:
`{"reasoning_effort": "high"}`). On E4B, thinking doubled the step's time and
did not change the eval; expect it to matter more on 26B.

**5. Measure it.** The ambiguity eval gained `reason-*` should-ask cases (vague
qualifiers, missing bases, missing measures) and `clear-*` should-stay-quiet
cases (complex but fully specified: shares with a stated base, top N by a named
measure, growth between named months).

**Lesson from building it:** most failures were not the model's. Gemma found
the right doubt; an old vetting rule dropped it, or an old step turned a data
request into "chat" with a prose question (now: a message naming a place, a
matched value or a data verb is always a data request). When asking fails, log
the model's raw doubts and the reason each was dropped before blaming it.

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

| **Period matches the decided one**: a period resolved in code must appear as exact start/end dates; `CURRENT_DATE()` is rejected | "last 6 minths of data" became 6 Jun – 6 Dec (counted back from today), a window holding one month of data |
| **Result sanity** (`result_check`, after the query runs): a share outside 0–100% is impossible; a share of exactly 100% for one place means the total was filtered too — asked once, since some rates really are 100% | "percent of ABHA IDs from Bihar" returned 100 (Bihar ÷ Bihar) |

An honest answer beats a confident wrong one: empty results say which
condition matched nothing and the data's date range; lossy joins add a "Note:".
When every attempt fails, the user is told **why** in plain words (from the tag
of the last check, e.g. "attaching names would have counted some rows more than
once") and what to try, instead of a generic "could not answer".

## Principle 5b — Handle complex questions by class, not case by case

"What states reported less than 20% of total ABHA IDs created in the last 6
months of data?" failed in three ways at once: the period was counted from
today, the model joined the one-row-per-district list (caught, then repeated
after the fix instruction), and it cut the list to 15. None of the fixes below
name this question; each closes a class of failure.

1. **Decide in code whatever can be decided in code.** Periods are resolved by
   `time_resolver.py` from the data's real date range: rolling windows ("last N
   days/weeks/months/quarters/years", typo-tolerant, Hindi/Hinglish), calendar
   periods, named months and ranges, FY/quarters. Relative periods count back
   from **the end of the data** when the user says "of data" or when the data is
   stale; the confirm card shows the exact dates and why. The model is given the
   dates; it never computes them. A **period-match check** then rejects SQL
   that does not use exactly those start and end dates (or uses
   `CURRENT_DATE`), except for comparison questions that need two periods.
2. **Repair mechanical mistakes in code** (`sql_fix.py`), before the checks. Each
   fixer is generic (profile- and data-driven, never a table name), proven (a
   data probe shows the rewrite cannot change the answer except by removing the
   mistake) and silent on doubt (leave the SQL to the normal repair loop):
   - a lookup joined on columns that don't identify one row → `SELECT DISTINCT`
     subquery, **only if** every column used from it is determined by the join
     keys (checked live) — the district list joined on `state_code` becomes one
     row per state;
   - a CTE alias used as a table inside a subquery → the CTE's own name;
   - a `LIMIT` the user never asked for (no top/bottom/highest/rank…) → raised
     to 500, so "which states…" lists every state;
   - **driven by a database error**: "Name state_code not found inside dab"
     (the outer query uses a column the CTE didn't select) → the column is added
     to the CTE's SELECT and GROUP BY, **only if** a probe on the CTE's own rows
     (its joins and WHERE) shows each group has one value of it. Probing the
     whole table is not enough: district code 0 ("unknown") spans 11 states, but
     inside a Bihar-only CTE the rule holds.
   - the same duplicating lookup as the **FROM** table others join onto
     (`FROM state_list JOIN per_state ON …`), not only as the joined table —
     Gemma writes it both ways, and the FROM form went unrepaired three times
     in a row;
   - **driven by a database error**: "Analytic function not allowed in WHERE"
     (`WHERE x / SUM(x) OVER () < 0.2`) → that condition moves to `QUALIFY`,
     which runs after window functions (`WHERE TRUE` stays when BigQuery needs
     it).
   Do NOT auto-complete what needs intent (e.g. a WITH chain missing its final
   SELECT): guessing could silently drop the threshold the user asked for.
3. **Give the repair loop memory.** The SQL step sees every rejected query of
   the turn with its reason; small models otherwise cycle back to attempt 1's
   mistake. When the same problem tag repeats, it is told to write a new query
   from scratch following a pattern. A query returned **verbatim** after being
   rejected (Gemma did this three times in a row, ignoring the error) is caught
   at once and re-asked in the same attempt. A `WITH` chain with no final
   SELECT gets one focused follow-up asking only for the final SELECT — the
   model's intent, never a guess by code. Attempts: 4.
4. **Give the model proven shapes** (`prompts.SQL_PATTERNS`): value per state
   with names, share of total (+ threshold), share of one place, districts
   within a state, trend, change between periods, per population. Each pattern
   aggregates first, attaches names from a DISTINCT map, and takes totals from a
   window function — the shapes small models get wrong from scratch.
5. **Check the result, not only the SQL**, where the answer has a known
   range (shares). Identify percentage columns by name (pct, percent, ratio,
   proportion) — never by "share": `total_shares` is a count of **Scan & Share**
   transactions, and the first version of this check blocked a correct answer.
   A heuristic check needs its own eval case for the look-alike.
6. **Measure classes.** The hard eval has `complex-*` cases (thresholds on
   shares, one place's share, top share, growth, districts within a state, a
   full list over a data-relative period) and a `set` judge: the answer must
   list exactly the reference items — a list cut short fails.
7. **A check must know list wording.** The "no invented breakdown" check
   treated "what states … % **of total**" as a request for one total ("total"
   matched; only "which" counted as list wording) and sent the model off
   course. "of (the) total" no longer counts as asking for a total, and "what
   <plural>" / "kaun se" count as list questions.
8. **Words that may be places get the place decision.** "south" matched a
   facility name ("South 24 Parganas…"), and that name match silently replaced
   the region-or-district question (asked 1 in 3). A name match on an uncertain
   place word is now dropped so the question stands (5 of 5).

## Principle 6 — Show the interpretation

The confirm card shows metric, place, period, breakdown, filters, **Matched to
data** (each phrase → stored value) and **Not found**. A user catches a wrong
mapping in one glance; this is the last line of defence and the cheapest one.

### Speak the user's language, never the database's

Officials see no table names, column names or SQL fragments, anywhere. The
prompts ask for everyday words, but small models slip, and several messages are
built in code from real identifiers (grounding labels, join caveats, the empty-
result diagnosis). So one filter (`plain.py`) rewrites **every** user-facing
string at two choke points: progress steps (`emit()`) and the stream output
(clarify/confirm cards, the final answer). It builds its vocabulary from the
live schema, so new tables and columns are covered automatically:
`healthid_top_indicators` → "ABHA ID creation data", `facility_type = 'Pharmacy'`
→ "facility type: Pharmacy", "(state_code = 10)" → dropped. Result headers are
shown as words ("Bihar ABHA count") and single numbers are rounded (2.88, not
2.8810077932815625). The SQL stays available, collapsed, under "View query".

### Show progress quietly: the current step, not the road ahead

The progress panel is collapsed by default, also while a turn runs: one line
shows the step running now (shimmering label, short detail) or "Waiting for
your input" (gold dot). Expanding it lists the steps so far, done ones ticked
and the current one spinning. It never lists the steps still ahead: an earlier
version showed the whole pipeline greyed out, and users found the long list of
what was left stressful rather than reassuring. While only the first step
exists there is nothing to expand (the list would repeat the header), so the
arrow appears once a second step starts. The panel never opens or closes on
its own.

### One calm "thinking" signal: the orb in the avatar slot

While a turn is live (running, or paused on a question / the confirm card) the
co-pilot's avatar is a thinking orb (`thinking-orbs` package, MIT, no
dependencies, installed with `--ignore-scripts`): the `composing` variant, drawn
at the detailed 64 px preset and scaled to the 32 px avatar slot
(`[&_canvas]:!size-8`), tinted ABDM navy, `theme="light"`. When the answer is
posted, the same orb comes to rest: held on one fixed frame of the
`composing` animation (t = 3 s, via the package's `frame` prop) and drawn
denser (`dots` 1.6, `dotSize` 1.1), so every finished answer shows the
identical, solid-looking still image. What we learned getting there:

- **One animation, in one place.** An orb in the progress line *and* the avatar
  was two things moving side by side; the progress line now carries text only.
- **One variant, not one per step.** Switching animation with each step
  (searching, solving, shaping…) was tried; users preferred the single
  `composing` orb — steady, and the step text already says what is happening.
- **Rest the orb on a chosen frame, never wherever it stopped.** The first
  attempt paused the plain `working` orb at the sparse 32 px preset, at a
  random moment, and it read as scattered dots. A generic sparkle badge and a
  drawn "bands" badge were then tried and rejected: neither related to the orb.
  Held frames of the other orb styles (globe, ring, constellation, strands)
  were compared too. What works is the same `composing` orb at the 64 px
  preset, held on one balanced frame and drawn denser, so it reads as a solid
  shape at 32 px and the switch from "working" to "answered" is seamless.
- **Use the 64 px preset scaled down**, not the 32 px one: the 32 preset is
  interpolated and looks sparse; the 64 preset scaled to 32 px matches the
  package's own "Thinking…" demo.
- **The resting orb is a vector and the tool's identity mark.** It is drawn as
  SVG from the package's own geometry (`frontend/scripts/make-orb-mark.mjs`
  writes `copilot-mark.svg`), so it is crisp at any size: large on the start
  screen, 32 px beside answers, and the browser tab icon. It also replaces a
  canvas per finished message with one shared image.
- **On the start screen the mark turns slowly** (`OrbMark.tsx`): the package's
  geometry drawn on a canvas sized for 96 px, not the 32 px live orb scaled up
  (which blurs). It starts on the static mark's frame, pauses when hidden or
  off screen, and falls back to the still SVG under reduced motion.
- The moving and resting orb use the same 32 px slot, so the bubble does not shift when the
  answer arrives.

### Look and feel: modern AI chat in ABDM navy

The visual system is recorded in `DESIGN.md` (tokens and rules); product facts
are in `PRODUCT.md`. In short: the familiar AI-chat layout on a white page,
ABDM navy (#264488) as the one accent, the NHA and ABDM logos in the header,
Inter bundled with the app (no font download at runtime), Indian number
formatting, and the orb as the only moving element. How it was chosen:
- Six directions were shown side by side (an OPD-slip, an abdm.gov.in portal,
  a metro-line, a star-atlas, a dark workbench, and modern AI chat). The user
  kept the existing layout and took modern AI chat's colours, with the logos.
- A static preview of the restyled screens (desktop answer, phone answer,
  start screen) was approved before any code changed.
- Phones are first-class: the header shortens to the logos and a menu, the
  section switch spans the width, chart exports merge into one Export menu,
  and the support line stays visible.

### Clarifying questions: one choice or several, decided in code

`graph/choice.py` decides per question whether the options exclude each other
(pick one) or combine (pick any); the model's prompt is unchanged, so how the
tool asks stays as validated. Multi-select only with a clear signal: the model
offered a catch-all option ("A combination of all…", "All of the above",
"Both"; the catch-all is then dropped), or the question asks which of several
things to include, show or compare. Never for place, period or word-meaning
questions (metric, qualifier, ranking, base, threshold), except a question
that is really about which details or fields to show, whatever its tag; place
and period questions are always single choice. Several picks come
back as one plain answer ("Facility type and Ownership"). Tests:
`tests/test_choice.py`, the graph test, and `frontend/src/lib/choices.test.ts`.

The progress list also always ends on a spinner while work is happening: if
no step is running (the gap between steps, or while work done during the
confirm card finishes), a "Working on the next step" row stands in.

### Answer extras that never change the answer

Five additions around an answer, plus lakh/crore number formatting. Each was built so it adds no time to the
answer and does not change how it is made. "Full pipeline" below means a click
sends a plain question that goes through every step, the confirm card and the
guardrails, exactly as if it were typed.

| Feature | How it stays safe | Code |
|---|---|---|
| **"Try asking" buttons on refusals** (guardrail and out-of-scope replies) | Fixed example questions from code, valid for every role; a click uses the full pipeline | `guardrails.EXAMPLES`, `nodes.finish` |
| **👍 / 👎 with optional reason** | Saved after the answer through its own endpoint (`POST /feedback`), linked to the answer's query-log id; users can rate only their own answers; admins read `GET /feedback` | `query_log/`, `FeedbackBar.tsx` |
| **Lakh / crore everywhere** (45,91,910 · 45.9L · 1.5Cr) | Changes only numbers the interface draws (tables, tiles, chart labels and tooltips); the model's written text is never rewritten. A switch to million was built and dropped at the user's request | `lib/totals.ts` (`fmtNum`), `lib/chartEngine.ts` (`compact`) |
| **Follow-up buttons** (*Break down by district*, *Show the monthly trend*, *Top 10 only*) | Chosen by code from the result's shape, so there is no model call; options the role can't use are hidden; a click uses the full pipeline | `lib/followups.ts` |
| **Place and measure suggestions while typing** | One list loaded at login (`GET /meta/places`; states only for viewers); matching happens in the browser with no request per keystroke; a district whose name exists in two states is written with its state, and the tool may still confirm which one | `lib/suggest.ts`, `meta/router.py` |
| **Headline tile for one-number answers, with "▲ x% vs previous period"** | Loaded after the answer is shown; uses the stored query of the user's own answer. Offered only when like-for-like: whole calendar months, data complete for both periods in every table the query reads, the query's only date logic is the period's own dates, and the rewritten query passes the validator, guardrails and role check. Otherwise the tile shows just the number. Verified against an independently written query on BigQuery | `chat/compare.py`, `HeadlineTile.tsx` |

Editable place and period chips were built and then dropped at the user's
request.

Learned while building them:
- **The model sometimes leaves a placeholder for the number** in a one-number
  answer ("was [SUM(overall_count)]"). The number is now put in its place, from
  the result rows (display only).
- **Open issue:** a viewer's state-level question can be refused when the
  model's query touches a district column, because the role check blocks it.
  The fix belongs in how the tool recovers from a role block (rewrite at state
  level), which changes answers, so it needs its own eval run.

## Principle 7 — Measure both directions, repeatedly

Optimising only "asks when it should" produces a tool that asks about
everything. Optimising only accuracy hides silent guesses. Use both evals, and
run each question several times — a small model varies between runs.

| Eval | What it measures | Command (from `backend/`) |
|---|---|---|
| `scripts/hard_eval.py` | Accuracy on hard questions (regions, codes, spellings, Hindi, double counting, partial names), scored against reference queries computed live. `HARD_EVAL_READ_SECONDS=15` shows the confirm card, "reads" it, and reports the time from the click to the answer; `HARD_EVAL_LLM_CACHE=1` turns on reply reuse (off by default) | `.venv/bin/python scripts/hard_eval.py [id]` |
| `scripts/ambiguity_eval.py` | **Ask recall** on 19 should-ask questions, **relevance** of what was asked, **quiet rate** on 18 clear questions; lists every unnecessary question | `.venv/bin/python scripts/ambiguity_eval.py [--runs 3] [id]` |

Results on Gemma 4 E4B (a small local model), 9-table sample data:

| Stage | Hard eval | Ask recall | Quiet rate |
|---|---|---|---|
| Graph only (before grounding) | 13/21 | — | — |
| + data profile, grounding, SQL checks | 17/21 | — | — |
| + join coverage, grain question | not run in full (both target cases pass) | 36/36 (100%) | 28/36 (78%) |
| + settled-question check, field repair, restriction coverage, word forms | 18/21 | 36/36 (100%), all relevant | 36/36 (100%) |
| + interpretation check, measure check | 18/21 | 34/36 (94%) | 36/36 (100%) |
| + model-server adaptation (client), governance regions, no widened filters, evidence add-back, missing-measure backstop, count settles the measure, no invented breakdown, code-decided region-vs-district | **21/21** | **36/36 (100%), all relevant** | **36/36 (100%)** |
| + complex-question classes (code-decided periods, SQL fixers, repair memory, patterns, result check), reasoning step, late questions, rescue, empty-threshold doubt — eval grown to 27 accuracy cases and 37 ask/quiet questions | **27/27** | **52/54 (96%), all relevant** | **51/51 (100%)** |
| + work-ahead on the confirm card, reply cache, "same-meaning options are settled" (rule 7b), empty-threshold doubt on every path — final check (38 ask/quiet questions; accuracy subset of 13 covering every type, in confirm mode) | **13/13** | **53/54 (98%), all relevant** | **50/51 (98%)** |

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

## Principle 9 — Make it faster without changing how answers are made

Speed work must not touch what the model sees or what the checks do. Three
changes met that bar (details and measurements: `langgraph-pipeline.md`,
"Speed"):

1. **Do the waiting in parallel, not the thinking differently:** BigQuery
   warm-up at startup, query checks run side by side, structural data probes
   kept on disk.
2. **Use the user's reading time:** while the confirm card waits, the steps
   after "yes" run on the card's exact state; they are reused only if the
   state is byte-for-byte the same, otherwise discarded. A speculative result
   that cannot be proven to come from identical inputs is never used.
3. **Don't ask the model the same thing twice:** a reply is reused only for an
   identical prompt to an identical model setup, from a turn that ended with
   an answer; the data query always runs live; re-asking in the same session
   gets fresh replies.

Verified on Gemma 4 E4B: with the confirm card and 15 s of reading, the answer
came ~1 s after the click on simple questions; the reply cache answered all 27
accuracy questions identically on a second run in 79 s instead of 16 minutes;
the 20% share question failed as often with work-ahead OFF as ON (the failures
were the model's own misreading, shown on the card).
Final confirm-mode run (13 questions, one or two of every type, card read for
15 s): 13/13 correct, median **7 s** from click to answer, worst 32 s (the
complex share questions), against 35–80 s for the whole turn. The two misses
in the matching ambiguity run were one-run-in-three variance: a vague
"high failures" answered without asking once, and "which state has the
most…" once asked what "most" means (candidate generic fix: never ask what a
plain superlative means).

**Evals on a laptop: check the model server is alive.** LM Studio was stopped
twice by macOS under memory pressure (16 GB) mid-eval. Every later question then
"stayed quiet" — the understand step fell back to the confirm card — which a
should-stay-quiet eval scores as a pass. Scan eval logs for connection errors
before trusting any number, and close other apps.

**Other eval habits that paid off.**
- Run evals and the app one at a time on a 16 GB laptop; the model server has
  one slot (`--parallel 1`), so a live chat during an eval slows both.
- Restart the backend after backend changes: the running app keeps the old code
  (the evals import the new code directly, so they can pass while the app is stale).
- For a quick check use the 13-question subset (one or two of every question
  type, comma list of ids to `hard_eval.py`); run the full 27 before a merge.
- The ambiguity eval prints the exact question asked on every over-ask; read
  it — "what does 'most' mean?" is a different problem from a real doubt.

Rejected because they change what the model sees: skipping the confirm card,
merging steps, trimming prompts. Tried and rejected because it gave nothing on
the local server: reordering prompts for prefix caching (Gemma's sliding-window
attention defeats llama.cpp's prompt reuse).

## Principle 10 — Guardrails in code, in layers, tested both ways

The full list (G1–G13) and how each is enforced: `docs/guardrails.md`. What
shaped it:

- **Never trust the model with a rule that must always hold.** Every
  guardrail is code. Prompts can be talked around, and a different model (26B
  at LTI) behaves differently, but code does not. Prompts were left unchanged,
  so accuracy and the reply cache are unaffected.
- **Stop it early, stop it again at the bottom.** A `guard` step refuses SQL
  or code, edit and delete requests, bulk-data and personal-data requests, and
  attempts to override the instructions, before any model sees the message.
  The SQL layer then enforces read-only, the table allowlist, no `SELECT *` on
  a table and row caps, for every caller (chat, Explorer, weekly report), in
  case a model writes something it should not.
- **Refusals are helpful.** Each refusal says what the tool *can* do. A refused
  reply keeps the question card open.
- **Over-blocking is a failure.** Patterns are narrow, with exclusions for
  analysis wording: "remove Bihar *from the comparison*", questions with "how
  many / kitne", a scope after "all data" ("… for Bihar by month"). The tests
  include 40 lookalike questions that must pass, and every eval question.
- **Bulk data is stopped by shape, not just words.** Raw-row results are cut to
  100 rows and every answer to 2,000. A dump cannot slip through by phrasing.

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
10. Pass every user-facing string through one plain-language filter (no table
    or column names); show progress as the whole pipeline.
11. Resolve periods in code against the data's real date range; repair
    mechanical SQL mistakes in code (proven by a data probe); give the repair
    loop the full history of rejected queries; give the model query patterns;
    check results that have a known range; explain failures honestly.
12. Keep two evals — accuracy and ask/stay-quiet — and run both on every change.

## Reusing this for a new dataset (e.g. PMJAY)

Almost all of the intelligence is generic: it works from the data profile, the
governance document and live data probes, never from table names. A new
dataset needs its **knowledge** replaced, not its logic rewritten.

**Replace (dataset knowledge):**

| What | Where | Notes |
|---|---|---|
| Table list and BigQuery names | `backend/app/config.py` (`table_map`, `BQ_*_TABLE` settings), `.env` | Keys are used everywhere else; pick short, stable keys |
| Code meanings, standard regions, domain rules, what each table counts | `backend/GOVERNANCE.md` | The most important file: the model reads it, and code parses its glossary (§11) |
| Schemas | `backend/app/db/schema.py` (loaded live); `reference/` | Column descriptions come from here |
| Data profile | `backend/data_profile.json` | Rebuilt automatically; never hand-edit |
| Plain-language names for users | `backend/app/graph/plain.py` (`TABLE_PLAIN`, `COLUMN_PLAIN`, `_ACRONYMS`), `frontend/src/lib/chartEngine.ts` (`pretty`) | Optional polish: unknown columns already become words |
| Products / measures that settle "which metric?" | `backend/app/graph/grounding.py` (`_PRODUCTS`) | e.g. claims, pre-auths, beneficiaries, hospitals for PMJAY |
| Prompt wording that names the domain | `backend/app/graph/prompts.py` ("India's ABDM data", examples in `SQL_PATTERNS`), `governance.py` | Keep the patterns' *shapes*; change the example measures |
| Geography | `backend/app/semantic/geography.py` + the state/district master table | Reusable as-is if the new data uses LGD codes |
| Role access | `backend/app/sql_safety/rbac_filter.py` | Re-check which columns restrict by state/district |
| Eval cases | `backend/scripts/hard_eval.py`, `backend/scripts/ambiguity_eval.py` | Rewrite the cases; keep the case **classes** below |

**Keep as-is (generic logic):** the LangGraph flow (`builder.py`, `nodes.py`,
`state.py`), grounding and the settled-question rules (`grounding.py`), SQL
checks (`sql_verify.py`), SQL fixers (`sql_fix.py`), period resolution
(`time_resolver.py`), the plain-language filter mechanism (`plain.py`),
per-step thinking and model-server adaptation (`client.py`), the progress view
(`ProgressPanel.tsx`) and thinking-orb avatar (`Avatar.tsx`), and the eval
harnesses.

**Order of work for a new build:**

1. Point `table_map` at the new tables; load schemas; build the profile and read
   it (date ranges, code columns, uniqueness of keys: the fan-out checks and
   fixers rely on it).
2. Write `GOVERNANCE.md`: what one row means in each table, which column is the
   measure (`SUM(x)` vs `COUNT(*)` vs `COUNT(DISTINCT id)`), coded values,
   joins that are safe, default period, regions.
3. Write the evals **before** tuning: for each class below, 1–3 accuracy cases
   with live reference queries, plus should-ask and should-stay-quiet
   questions. Classes that mattered here and will matter for claims data:
   regions and spellings, Hindi/Hinglish, coded values and synonyms,
   double counting through a lookup join, partial names, date columns stored as
   DATETIME, top-N by a named measure, share of total with a threshold, one
   place's share, growth between periods, sub-units within a unit, a full list
   over a data-relative period, vague qualifiers ("low", "lagging", "good"),
   missing comparison bases, missing measure, out-of-scope.
4. Run both evals on the target model (and on the small local one); fix by
   **class**, re-run both, record the numbers in Principle 7's table.
5. Domain checks to add for PMJAY-like data: amounts (claim vs approved vs paid
   — a "which amount?" question), status flows (submitted → approved → paid:
   "claims" may mean any of them), dates (admission vs discharge vs claim
   date: a "which date?" question), packages/procedures as coded values.
   These belong in `GOVERNANCE.md` and the grounding evidence rules, not in
   prompts.

## Where it lives

| Concern | Code |
|---|---|
| Data profile | `backend/app/semantic/profile.py` |
| Disk cache of structural data probes (uniqueness, code → name) | `backend/app/semantic/probe_cache.py` |
| Work ahead while the confirm card waits | `backend/app/graph/speculate.py` |
| Reuse of model replies for repeated prompts | `backend/app/nl_to_sql/llm_cache.py` |
| Grounding, evidence rules, grain question, settled-question check | `backend/app/graph/grounding.py` |
| Model-server adaptation, JSON extraction | `backend/app/nl_to_sql/client.py` |
| SQL data checks (literals, fan-out, coverage, invented breakdown, period match), result sanity, empty-result diagnosis (incl. threshold ranges) | `backend/app/graph/sql_verify.py` |
| Code repairs for mechanical SQL mistakes | `backend/app/graph/sql_fix.py` |
| Period resolution (data-anchored) | `backend/app/semantic/time_resolver.py` |
| Query patterns for complex shapes | `backend/app/graph/prompts.py` (`SQL_PATTERNS`) |
| Steps, backstops, routing; reason / rescue / late questions | `backend/app/graph/nodes.py`, `backend/app/graph/builder.py` |
| Reasoning and rescue prompts | `backend/app/graph/prompts.py` (`reason_system`, `rescue_system`) |
| Per-step thinking mode | `backend/app/nl_to_sql/client.py` (`llm_step`, `LLM_THINKING_*`) |
| Plain language for users (no table/column names) | `backend/app/graph/plain.py`, `frontend/src/lib/chartEngine.ts` (`pretty`) |
| Progress view (collapsed, current step only) | `frontend/src/components/ProgressPanel.tsx` |
| Thinking orb: moving while a turn is live, at rest after | `frontend/src/components/Avatar.tsx` |
| Answer extras: feedback, follow-ups, suggestions, headline tile | `frontend/src/lib/{followups,suggest}.ts`, `backend/app/chat/compare.py`, `backend/app/meta/` |
| Guardrails (input guard, read-only, no bulk / personal data, on-topic replies) | `backend/app/guardrails.py`, `backend/app/sql_safety/`, `docs/guardrails.md` |
| Place resolution (longest match, uncertain compass districts) | `backend/app/semantic/geography.py`, `backend/app/nl_to_sql/pipeline.py` |
| Code glossary, standard regions and domain rules | `backend/GOVERNANCE.md` (§11) |
| Evals | `backend/scripts/hard_eval.py`, `backend/scripts/ambiguity_eval.py` |

Not built yet: learning from user corrections (saving confirmed
question → interpretation pairs as examples for later questions).
