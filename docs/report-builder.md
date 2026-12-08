# Report Builder (experimental)

Status: **Phases 1–3 built on `feature/report-builder`** (not merged into main):
catalogue, blocks with facts and checked analysis, the builder UI, fixed
weekly / monthly reports, Word and PDF export (Phase 1); saved metrics built
in Chat (Phase 2); saved reports (Phase 3). The old Weekly report is removed
on this branch. Still open: sharing reports, an official NHA template.

## What it is

A section of the Co-Pilot where any official builds a professional report from
ABDM data:

- a **metric library** grouped by data category, plus **My metrics** (metrics
  you built yourself);
- a **document canvas**: drag metrics onto it (or tap **Add** on a phone),
  reorder them, change each one's chart type and period;
- every block on the doc shows the **number or breakdown, a chart, a plain
  description of what the metric measures, and a short analysis** written from
  the block's own computed facts;
- **Build a metric**: ask for it in **Chat** (the full pipeline: understand,
  clarify, confirm, write and check SQL, run); under the answer choose **Save as
  metric**. It appears in **My metrics** in the library and can be dragged onto
  any report (the library's "Build a metric in Chat" link opens Chat);
- **Saved reports**: **Save** keeps the report (title, dates, state, blocks and
  chart types) and **My reports** reopens or deletes it; numbers are always
  recomputed when it is opened;
- **Fixed reports**: a Weekly / Monthly toggle with a date range. The metric set
  is fixed; the charts, analysis and explainers follow the data;
- **Export** the report as **Word (.docx)** and **PDF**, in a generic
  professional format with the NHA and ABDM logos.

## Decisions (from the brief)

| Question | Decision |
|---|---|
| Report format | No NHA template exists yet: a generic professional format with the NHA and ABDM logos, a title page, contents, numbered sections, captions and a disclaimer. Replaceable later with an official template. |
| Metric catalogue | No list exists: the catalogue below covers each data category's important aspects (volume, trend, geography, mix, quality). Adjust freely. |
| Access | All roles. Role limits on data still apply per metric (a viewer gets national and state metrics; district and facility metrics need analyst / senior analyst). |
| Export | Word and PDF must work, **offline**: generated on the server with pure-Python libraries (python-docx, ReportLab, Matplotlib); no browser, LibreOffice or internet needed. |
| Model | At most Gemma 26B / 31B (local Gemma E4B in development). |
| Branch | Separate feature branch until the feature is proven. |

## Accuracy is the north star

1. **Numbers never come from the model.** Catalogue metrics are vetted SQL
   templates; custom metrics are SQL confirmed by the user through the chat
   pipeline. The model never computes a figure.
2. **Facts in code, words from the model.** For each block, code computes the
   facts (total, previous-period value and change, rank, share of the top
   items, peak and latest values of a trend). The model writes the analysis
   around those facts only.
3. **Number check.** Every number in a generated analysis must match a computed
   fact (allowing for rounding and lakh/crore formatting). If not, the analysis
   is regenerated once with the mismatch named; if it still fails, a plain
   analysis written by code from the facts is used instead. A wrong number never
   reaches the doc.
4. **Descriptions from the catalogue, not the model.** Each catalogue metric has
   a written explainer (what it counts, the source table in plain words,
   caveats). Custom metrics carry the meaning the user confirmed.
5. **Like-for-like comparisons only.** A previous-period comparison is shown
   only when the data fully covers both periods for the metric's table (the
   same rule as the chat's headline tile). Otherwise the block says the data
   does not cover the earlier period.
6. **Coverage notes.** Tables start on different dates (for example Scan &
   Share and record linking start in April 2026; Scan & Pay goes back to 2024).
   A block whose period is only partly covered says so.
7. **Missing days.** Bounds alone miss gaps inside the data (for example Scan
   & Share has data for only 24 of May 2026's 31 days, which turned a modest
   change into "+33%"). Comparisons check the days with data in both periods,
   counted all-India; if either has gaps the comparison is marked
   approximate, the analysis says so, and the executive summary is given no
   change figures for that block at all.
8. **Guardrails unchanged.** Every query passes the validator (read-only, only
   ABDM tables, no SELECT *), the role check, and the row caps.
9. **Tested definitions.** Every catalogue metric is tested on live data against
   an independently written reference query (the chat evals' gold queries
   where they exist).
10. **Prose is checked, not trusted.** Besides the number check, an analysis
    or summary is rejected (one retry, then the code-written text) when it
    claims a rise or fall the facts do not give, or when it copies field names
    or JSON from the facts. A reply stored in the cache is checked again
    before it is reused.

## Saved metrics (Phase 2)

A saved metric is the user's own **successful** chat answer, kept for reports.

- **Where its SQL comes from.** The server takes the SQL from the query log
  entry of that answer (it must belong to the user and have run successfully),
  never from the browser. On every use it passes the validator and the role
  check again, with the user's current role.
- **Shape.** One row with one number is a figure (with the row's name when it
  has one, e.g. "which state created the most"); exactly one label and one
  number is a trend (date-like labels) or a ranking; anything else is shown as
  a plain table with nothing derived from it.
- **Period.** It follows the report's dates only when its only date logic is
  its own period's date literals (the headline tile's strict rule), so moving
  them is like-for-like. Otherwise it stays on the period it was built for (or
  all data, or "dates as set in the saved query" when a follow-up carried dates
  the log did not resolve) and the block says it does not follow the report.
- **Place.** Taken from the answer's resolved place, else read from the SQL's
  own state / district filters (a follow-up can carry a place from the
  conversation that the log does not show). The report's state filter never
  changes a saved metric; the block says so.
- **Totals and shares** only when the value is certainly a plain SUM or COUNT
  (not an average, rate, ratio, window share or distinct count, which do not
  add up); no pie otherwise. A query with LIMIT is a top N (no total of a cut
  list); a capped list says "first N rows only".
- **Rankings** are sorted by value, so "leads" is always true. **Trends** get
  readable labels and partial buckets (outside the period or the data) are
  excluded from peaks and changes.
- **No previous-period comparison** for saved metrics, so their analyses may
  not describe a change (enforced by rule 10). The executive summary is told
  each block's own period when it differs from the report's.
- Stored per user in `backend/reports.sqlite` (git-ignored); up to 100 saved
  metrics and 50 saved reports per user.

## Metric catalogue

Period-aware metrics use the report's date range; snapshot metrics (bridge
links, bridge status) are current state. Where a state filter is set, metrics
are scoped to it. Trend metrics pick their grain from the range: daily up to
31 days, weekly up to 120 days, monthly beyond.

| Category | Metric | Measure (source) | Shape | Charts | Min role |
|---|---|---|---|---|---|
| ABHA | ABHA IDs created | `SUM(overall_count)` (ABHA table, `created_date`) | number + previous period | tile | viewer |
| ABHA | ABHA creation trend | same, by day/week/month | trend | line, bar, area, table | viewer |
| ABHA | ABHA IDs by state | same, by state | ranking | bar, pie, table | viewer |
| ABHA | ABHA IDs by district (selected state) | same, by district | ranking | bar, table | analyst |
| Facilities | Facilities verified | `COUNT(DISTINCT hfr_id)` (facility registry, `verified_date`) | number + previous period | tile | viewer |
| Facilities | Facility verification trend | same, by period | trend | line, bar, table | viewer |
| Facilities | Facilities by ownership | same, by ownership (Government / Private / Public-Private) | mix | pie, bar, table | viewer |
| Facilities | Facilities by type | same, by `facility_type_name`, top 10 | ranking | bar, table | viewer |
| Facilities | Facilities by state | same, by state | ranking | bar, table | viewer |
| Professionals | Health professionals registered | `SUM(registered_count)` (HPR, `created_date`) | number + previous period | tile | viewer |
| Professionals | Professional registration trend | same, by period | trend | line, bar, table | viewer |
| Professionals | Professionals by type | same, by Doctor / Nurse / Pharmacist | mix | pie, bar, table | viewer |
| Professionals | Professionals by state | same, by state | ranking | bar, table | viewer |
| Record linking | Health records linked | `SUM(record_linked_count)` (linking, `created_date`) | number + previous period | tile | viewer |
| Record linking | Record linking trend | same, by period | trend | line, bar, table | viewer |
| Record linking | Records by document type | `SUM(<type>_count)` for the 8 document types | mix | bar, pie, table | viewer |
| Record linking | Records linked by state | same, by state | ranking | bar, table | viewer |
| Record linking | Top bridges by records linked | same, by bridge (`partner_name`), top 10 | ranking | bar, table | viewer |
| Facility–bridge links | Active facility–bridge links | `COUNTIF(active = 't')` (linked facilities) | number (current) | tile | viewer |
| Facility–bridge links | Top bridges by active links | same, by bridge, top 10 | ranking | bar, table | viewer |
| Scan & Share | Scan & Share transactions | `SUM(counts)` (Scan & Share, `date_created`) | number + previous period | tile | viewer |
| Scan & Share | Scan & Share trend | same, by period | trend | line, bar, area, table | viewer |
| Scan & Share | Scan & Share by state | same, by state | ranking | bar, pie, table | viewer |
| Scan & Share | Scan & Share by ownership | same, by facility ownership | mix | pie, bar, table | viewer |
| Scan & Share | Top facilities by Scan & Share | same, by facility, top 10 | ranking | bar, table | senior analyst |
| Scan & Pay | Scan & Pay transactions | `SUM(facility_count)` (Scan & Pay, `date_created`) | number + previous period | tile | viewer |
| Scan & Pay | Scan & Pay amount | `SUM(payment_amount)` | number + previous period | tile | viewer |
| Scan & Pay | Scan & Pay success rate | successful / all transactions (by `facility_count`) | number + previous period | tile | viewer |
| Scan & Pay | Scan & Pay by payment status | transactions and amount by status | mix | bar, pie, table | viewer |
| Scan & Pay | Scan & Pay trend | transactions by period | trend | line, bar, table | viewer |
| Scan & Pay | Scan & Pay by service type | transactions by `service_type`, top 10 | ranking | bar, table | viewer |
| Bridges | Bridges by status | count by status (Active / Deactivated / Consumer) | mix (current) | pie, bar, table | viewer |

### Fixed reports (Weekly / Monthly)

Same metric set for both; the period is the selected week or month, compared
with the one before it.

1. ABHA IDs created, with the trend and the top states
2. Facilities verified, with the ownership mix
3. Health professionals registered, with the type mix
4. Health records linked, with the document-type mix
5. Scan & Share transactions, with the top states
6. Scan & Pay transactions, amount and success rate, with the status mix
7. Active facility–bridge links, with the top bridges

Plus an executive summary written from the facts of all blocks.

## Architecture

```
Frontend (Report Builder tab)
  Metric library (+ My metrics)  |  Document canvas (blocks, chart per block)  |  Save / My reports
        │ drag / Add            │ edit                 │
        ▼                       ▼                      ▼
Backend /reports/*
  catalogue.py   metric definitions (SQL templates, explainers, roles, charts)
  compute.py     run a block: build SQL → validator + role check → BigQuery → facts
  facts.py       code-computed facts (totals, change, rank, share, peak)
  narrate.py     one model call per block (+ one summary) and the number check
  custom.py      saved metrics: build from a chat answer, shape, period, place, block
  store.py       saved reports and custom metrics (SQLite, per user)
  export.py      Word (python-docx) and PDF (ReportLab), charts by Matplotlib
  router.py      API (fixed weekly / monthly specs included)
Build a metric → ask in Chat, then "Save as metric" under the answer:
  POST /reports/metrics {query_id, name} (the server reads the SQL from the log)
```

A report is a list of block specs (`{metric, chart, params}`). The server always
computes the numbers; exports recompute from the specs, so a downloaded doc
always reflects the data, never stale numbers from the browser.

### API

| Endpoint | Purpose |
|---|---|
| `GET /reports/catalogue` | Metrics the user's role can use, by category, plus `my_metrics` |
| `POST /reports/block` | Compute one block (data + facts); `custom:<id>` for a saved metric |
| `POST /reports/analysis` | The block's checked analysis |
| `POST /reports/summary` | Executive summary from the blocks' facts |
| `GET/POST /reports/metrics`, `DELETE /reports/metrics/{id}` | The user's saved metrics |
| `GET/POST /reports/saved`, `GET/DELETE /reports/saved/{id}` | The user's saved reports |
| `POST /reports/fixed` | Build the weekly / monthly report |
| `POST /reports/export` | Word or PDF of a report spec |

## Load: model calls and queries

| Action | Model calls | BigQuery queries |
|---|---|---|
| Add a catalogue metric | 1 (its analysis; cached while data is unchanged) | 1–2 (value + previous period) |
| Change chart type | 0 | 0 |
| Change the report period / state | 1 per block analysis refreshed | 1–2 per block |
| Build a custom metric | ~6–8 (the chat question), up to ~10 with retries; saving adds 0 | 2–4 for the question; 1 to save |
| Reuse a saved custom metric | 1 (its analysis; cached) | 1 |
| Executive summary | 1 | 0 |
| Fixed weekly / monthly report | ~8 (7 blocks + summary) | ~15–20 |
| Export Word / PDF | 0 (uses cached analyses) | 1–2 per block (recompute) |

Analyses are cached by the block's facts, so reopening or exporting a report
does not call the model again. On a GPU server (vLLM) several block analyses
run at once; on a laptop they run one after another.

## What was verified (Phase 1)

- All 32 metrics pass the validator and role check and run on live data,
  all-India and for a state.
- Every breakdown adds up exactly to its total (all-India and Bihar, including
  Bihar's 38 districts); state names come from a left join so unmapped codes are
  kept, labelled by code.
- Seven values match the chat evals' gold queries exactly (Bihar ABHA
  45,91,910; Government facilities 45,300; doctors 1,13,005; active links
  1,85,621; pharmacies 44,133; pending Scan & Pay 1,520; prescriptions in
  Andhra Pradesh 5,826).
- A 17-block monthly report exports to PDF (10 pages) and Word with logos,
  summary, charts, tables, explainers, analyses and notes; on the laptop's
  Gemma E4B the first export takes about 4.5 minutes (one model call per
  block), later ones seconds (cached).
- Facts were renamed after a test showed the model misreading a count of
  categories as a count of facilities; trend peaks ignore partial periods; and
  daily trends get no first-to-last comparison.

## What was verified (Phases 2 and 3)

- Saved from real chat answers through the API: a Bihar figure that follows
  the report period (built for June, moved to May: 8,26,464, and to April for
  Scan & Share: 28,67,575), a monthly trend, a complete ranking (shares add to
  100%), a top-10 ranking (no shares), and a capped 100-row table.
- A follow-up answer whose log had no place ("what is this number
  month-wise?") was labelled "All India" while its SQL filtered Bihar; place
  and dates are now read from the SQL, and the block says Bihar.
- The model wrote "an increase" for a figure with no comparison, and copied
  `_display:` field names into one analysis; both are now rejected (rule 10).
- In the browser: Save as metric under a live chat answer, My metrics in the
  library, the blocks on a report, Save, My reports; PDF and Word exports with
  saved metrics (plain tables in print show at most 6 columns and 15 rows).

## Phases

1. **Builder core:** catalogue, block compute + facts + analysis with the number
   check, canvas with drag and drop and chart switching, Word and PDF export,
   fixed weekly / monthly reports. Weekly report button removed.
2. **Build a metric (built):** Save as metric from a chat answer, My metrics in
   the library, reuse on any report with the rules above.
3. **Saved reports (built):** Save and My reports. Still open: sharing reports
   with others, report templates, an official NHA format.

## Testing

- Every catalogue metric: SQL passes the validator and role check; live value
  equals an independent reference query.
- Facts: unit tests (change, share, rank, coverage).
- Number check: unit tests with right and wrong analyses.
- Export: Word and PDF files open and contain every block.
- Saved metrics (`tests/test_reports_custom.py`): moving periods only when
  certain, shape / unit / additivity detection, place and dates from SQL,
  partial periods, owner-only saving and use, per-user store, the endpoints,
  and the prose checks.
- Chat accuracy evals re-run before any merge (the builder reuses the pipeline).
