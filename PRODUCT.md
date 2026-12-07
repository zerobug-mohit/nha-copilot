# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

NHA and ABDM officials: national (NHA HQ) and state programme teams, in four
access roles: viewer (national and state figures), analyst (plus district),
senior analyst (plus individual facilities) and admin. They ask about ABDM
rollout in English, Hindi or Hinglish, typed or spoken, to prepare reviews,
reports and decisions. They use it **on desktops and phones equally**: at
their desks and in review meetings, and on the move or during field visits.

## Product Purpose

Let officials ask ABDM digital-adoption data questions in plain language and
get a trustworthy answer: a number, breakdown or trend with a chart or table,
a short analysis, and the query used. It covers health facility (HFR) and
professional (HPR) registration, ABHA creation, health-record linking, and
Scan & Share / Scan & Pay adoption, by state, district, facility type and
period. Success: an official gets the right figure fast, and never gets a
confident wrong one.

## Positioning

It asks before it guesses. Every question is checked against the real data;
when a question can be read in more than one way, the co-pilot asks, then
confirms its understanding ("Did I understand correctly?") before running
anything. It shows its steps and its query, works in Hindi and Hinglish, and
runs on a self-hosted model so ministry data stays in-house.

## Operating Context

- Chat is the core: question → (clarifying questions) → confirm card →
  answer with chart/table, analysis, follow-up suggestions and feedback.
- Other areas: Data Explorer (proactive insight cards) and a Weekly report
  (PPT/Excel export).
- Answers are exported to PowerPoint and Excel for review meetings.
- Data is a read-only copy of ABDM adoption tables on BigQuery; the model is
  local Gemma now and Gemma 26B at the implementation partner (LTI) later.

## Capabilities and Constraints

- Read-only; guardrails refuse SQL/code input, data edits, bulk dumps,
  personal data and off-topic chat (docs/guardrails.md).
- Role limits always apply; lists of individual rows are capped.
- Numbers display in Indian grouping with lakh/crore.
- Live progress is calm: only the current step shows; a single "composing"
  thinking orb in the avatar slot while working, the orb at rest after.
- Open decision: how official the product should look, either an
  official ABDM-family product (NHA/ABDM logos, government conventions) or an
  internal tool with ABDM flavour. The user asked to see variations of both.

## Brand Commitments

- Part of the ABDM / National Health Authority family; the overall feel
  should centre on ABDM's own (abdm.gov.in): professional, good, smooth.
- NHA and ABDM logos may be used.
- The "composing" thinking orb (thinking-orbs) is the co-pilot's live signal.

## Evidence on Hand

- Real product: the running app (frontend/), its copy, and real answers from
  the ABDM data (e.g. 1,30,891 registered facilities by ownership).
- Official logos from abdm.gov.in (NHA wordmark SVG, ABDM emblem PNG) for
  mockups; final use pending confirmation of the official asset files.
- No testimonials, usage statistics or endorsements exist; none may be
  invented.

## Product Principles

1. Trust over speed: never a confident wrong number; ask when in doubt.
2. Calm, not busy: show what has happened, not the road ahead.
3. Plain language for officials: no table or column names, Indian number
   conventions, Hindi and Hinglish welcome.
4. Every extra around an answer is optional and never changes the answer.

## Accessibility & Inclusion

Good practice, no formal mandate: readable contrast, keyboard use, text that
scales, screen-reader labels, and full use on phones.
