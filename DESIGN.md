---
name: NHA Analytics Co-Pilot
description: Plain-language ABDM analytics for NHA officials, in the modern AI-chat idiom with ABDM navy as the one accent.
colors:
  abdm-navy: "#264488"
  abdm-navy-deep: "#1b346e"
  abdm-navy-mid: "#3a5ba3"
  navy-wash: "#eef2fa"
  selection-wash: "#dbe3f4"
  page: "#ffffff"
  surface-soft: "#f4f5f7"
  line: "#e5e7eb"
  line-strong: "#d1d5db"
  ink: "#111827"
  ink-muted: "#4b5563"
  ink-faint: "#6b7280"
  gold: "#b08400"
  gold-wash: "#fcf8ea"
  danger: "#a52c2c"
  danger-wash: "#fbeded"
  good-text: "#1f7a32"
typography:
  welcome:
    fontFamily: "Inter, system-ui, Segoe UI, Roboto, Noto Sans Devanagari, sans-serif"
    fontSize: "26px"
    fontWeight: 600
    letterSpacing: "-0.01em"
  title:
    fontFamily: "Inter, system-ui, sans-serif"
    fontSize: "15px"
    fontWeight: 600
  answer:
    fontFamily: "Inter, system-ui, sans-serif"
    fontSize: "15px"
    fontWeight: 400
    lineHeight: 1.55
  body:
    fontFamily: "Inter, system-ui, sans-serif"
    fontSize: "14px"
    fontWeight: 400
    lineHeight: 1.55
  label:
    fontFamily: "Inter, system-ui, sans-serif"
    fontSize: "12.5px"
    fontWeight: 500
rounded:
  sm: "5px"
  md: "8px"
  control: "10px"
  card: "12px"
  bubble: "18px"
  pill: "999px"
spacing:
  xs: "4px"
  sm: "8px"
  md: "12px"
  lg: "16px"
  xl: "20px"
components:
  button-primary:
    backgroundColor: "{colors.abdm-navy}"
    textColor: "{colors.page}"
    rounded: "{rounded.pill}"
    padding: "8px 16px"
  button-primary-hover:
    backgroundColor: "{colors.abdm-navy-deep}"
  button-outline:
    backgroundColor: "{colors.page}"
    textColor: "{colors.ink-muted}"
    rounded: "{rounded.md}"
    padding: "6px 12px"
  segmented-track:
    backgroundColor: "{colors.surface-soft}"
    rounded: "{rounded.control}"
    padding: "3px"
  segmented-selected:
    backgroundColor: "{colors.page}"
    textColor: "{colors.abdm-navy}"
    rounded: "{rounded.md}"
  chip:
    backgroundColor: "{colors.page}"
    textColor: "{colors.ink-muted}"
    rounded: "{rounded.pill}"
    padding: "4px 12px"
  user-bubble:
    backgroundColor: "{colors.surface-soft}"
    textColor: "{colors.ink}"
    rounded: "{rounded.bubble}"
    padding: "10px 16px"
  insights-panel:
    backgroundColor: "{colors.surface-soft}"
    rounded: "{rounded.card}"
    padding: "12px 16px"
  chart-card:
    backgroundColor: "{colors.page}"
    rounded: "{rounded.card}"
    padding: "16px"
  ask-bar:
    backgroundColor: "{colors.page}"
    rounded: "26px"
    padding: "6px"
---

# NHA Analytics Co-Pilot design system

## Overview

The familiar modern AI-chat idiom, a white page and a calm conversation
column, made unmistakably part of the ABDM family by two things only: the NHA
and ABDM logos in the header, and ABDM navy as the single accent. It is an
Operate surface: officials come to get a figure, on desktops and phones
equally, so clarity, quiet and consistency outrank expression. The thinking
orb (the `composing` variant of thinking-orbs) is the one moving element: it
moves while a turn works and rests, held on one frame, once the answer lands.
The resting orb is also the **Co-Pilot's identity mark**: a true vector
(`frontend/src/assets/logos/copilot-mark.svg`, generated from the package's own
geometry by `frontend/scripts/make-orb-mark.mjs`). It appears large (80–96px)
on the start screen, beside every finished answer (32px) and as the browser tab
icon. Regenerate it after any change to the orb's colour or density.

## Colors

- **ABDM navy** (`#264488`) is the only accent: primary buttons, the selected
  tab or segment, links, chart bars, insight headings, focus rings, the caret
  and the orb. Deep navy (`#1b346e`) is its hover; the navy wash (`#eef2fa`)
  is its hover tint on light controls.
- Everything else is neutral: a white page, soft grey (`#f4f5f7`) for
  segmented tracks, the user's bubble and the insights panel, and grey lines.
- Text tones all meet 4.5:1 on white: ink `#111827`, muted `#4b5563`, faint
  `#6b7280`.
- State colours (gold for clarifications and out-of-scope, red for errors,
  green for success) appear only where they carry meaning.
- Multi-series charts use the categorical palette in `ChartView.tsx`;
  single-series charts are navy.
- Exports (PowerPoint, Excel) use the same navy and ink.

## Typography

Inter, bundled as a variable font (`src/assets/fonts`, Latin and Latin
Extended), with the system's Devanagari face for Hindi. One family, clear
steps: welcome heading 26px/600, titles 15px/600, answers 15px, body 14px,
labels and controls 12.5–13.5px/500. Numbers use Indian grouping (45,91,910)
and lakh/crore labels (45.9L, 1.5Cr), with tabular figures in tables. The
PowerPoint and Excel exports keep Trebuchet MS, which every office PC has.

## Layout

- Header: NHA wordmark, a hairline divider, the ABDM emblem, then the title.
  The section switch sits in the centre on desktop and spans the full width
  under the header below 768px. On phones, the role, Weekly report and Sign
  out move into a menu.
- Conversation: one centred column (max 768px) with generous vertical space.
  Answers sit beside the 32px orb with no card around them.
- Ask bar: one rounded bar at the foot with the mic inside, then the
  disclaimer and the support line, on every screen size.
- Start screen: the identity mark (96px, 80px on phones), slowly turning, a
  heading, one line of help, and the suggested questions in two columns (one
  column on phones). The mark animates via `OrbMark.tsx`, which draws the same
  geometry crisply at any size, starts on the static mark's frame, pauses when
  hidden or off screen, and shows the still SVG under reduced motion. Nothing
  else moves on that screen, so it stays the only moving element.

## Elevation & Depth

Mostly flat, with tonal layering (soft grey panels on white). Two shadows:
`soft` (1px, for the selected segment) and `pop` (4px 18px, low opacity, for
menus, popovers, the login card and the ask bar). Both carry an offset and a
soft blur, tinted from the ink.

## Shapes

Rounded but not soft: 8px controls, 10px segmented tracks, 12px cards and
panels, 18px bubbles (the user's tail corner 4px), pills for chips and the
primary button. Hairline 1px borders in the line grey.

## Components

- **Segmented control** (sections, Chart/Table, Bar/Pie): a soft-grey track;
  the selected option is a white chip with navy text and the soft shadow.
- **Clarify choices**: pill options; single-select picks one, multi-select
  ("Pick one or more" beside the question) toggles, and a selected pill shows
  a tick. Selected pills are navy with white text.
- **Chips** (follow-ups, try-asking): outline pills, muted text, navy border
  and text on hover.
- **Progress panel**: a white, bordered row, collapsed by default, showing the
  current step; nothing ahead of it is listed.
- **Insights panel**: soft grey, a navy heading with a drawn bulb icon, muted
  bullet text with navy markers.
- **Chart card**: a white, bordered card; PPT and Excel buttons on desktop,
  one Export menu on phones.
- **Icons**: drawn SVG, 2px stroke, round caps; never text glyphs or emoji.

## Do's and Don'ts

- Do keep navy the only accent; add colour only for state or data series.
- Do keep the logos as the official files; replace the abdm.gov.in copies with
  NHA's originals (ideally SVG) before release.
- Do keep one moving element at a time (the orb); progress text may shimmer.
- Don't box answers in cards, or add a second animation beside the orb.
- Don't show the steps still ahead, or raw table and column names.
