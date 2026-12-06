"""Natural-language time reference resolution — decided in code, not by the model.

Converts phrases into explicit [start, end) date ranges:

  * rolling windows: "last 6 months", "past 30 days", "previous 2 quarters",
    "pichhle 3 mahine", "पिछले 6 महीने"; typo-tolerant units ("6 minths");
  * calendar periods: "last month", "last quarter", "this year", "last year";
  * named months: "May 2026", "Jan to Mar 2026", "since April", "in March";
  * financial years / quarters: "FY2025-26", "Q2 2025-26"; plain years: "in 2026".

ANCHOR. Relative phrases are measured back from an anchor, normally today. The
anchor moves to the END OF THE DATA when
  - the user says so ("last 6 months of data", "latest available data"), or
  - the data is stale (today is past the last date in the data) — otherwise
    "last 6 months" on 6 Dec would cover months that hold no data at all.
Every shift is stated in `note`, which the confirm card shows, so the user sees
exactly which dates will be used.

The data's date range comes from the data profile (all date columns of all
tables); constants are only a fallback for offline tests. Pass `bounds` to make
results deterministic.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from dateutil.relativedelta import relativedelta

# Fallback only (offline, no profile): the prototype data's overall window.
DATA_WINDOW_START = date(2024, 7, 1)
DATA_WINDOW_END = date(2026, 7, 11)  # exclusive upper bound


@dataclass
class TimeResolution:
    status: str  # "resolved" | "none"
    start: date | None = None
    end: date | None = None  # exclusive
    label: str | None = None
    outside_data_window: bool = False
    note: str | None = None


def data_bounds() -> tuple[date, date]:
    """(first date, last date) present in the data, inclusive, from the profile."""
    try:
        from app.semantic.profile import get_profile

        los, his = [], []
        for t in (get_profile().get("tables") or {}).values():
            for lo, hi in (t.get("dates") or {}).values():
                los.append(datetime.fromisoformat(str(lo)[:10]).date())
                his.append(datetime.fromisoformat(str(hi)[:10]).date())
        if his:
            return min(los), max(his)
    except Exception:  # noqa: BLE001 - offline: use the fallback window
        pass
    return DATA_WINDOW_START, DATA_WINDOW_END - timedelta(days=1)


def _fy_range(fy_start_year: int) -> tuple[date, date]:
    """Indian financial year: 1 Apr Y -> 1 Apr Y+1 (exclusive)."""
    return date(fy_start_year, 4, 1), date(fy_start_year + 1, 4, 1)


def _quarter_range(fy_start_year: int, q: int) -> tuple[date, date]:
    # Q1 Apr-Jun, Q2 Jul-Sep, Q3 Oct-Dec, Q4 Jan-Mar
    start = date(fy_start_year, 4, 1) + relativedelta(months=3 * (q - 1))
    return start, start + relativedelta(months=3)


# --------------------------------------------------------------------------- #
# vocabulary
# --------------------------------------------------------------------------- #
_NUMBER_WORDS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "eighteen": 18, "twenty": 20, "thirty": 30, "ninety": 90,
    "ek": 1, "do": 2, "teen": 3, "char": 4, "chaar": 4, "paanch": 5, "panch": 5, "chhe": 6, "che": 6,
    "saat": 7, "aath": 8, "nau": 9, "das": 10, "barah": 12,
}
# Units, typo-tolerant ("minths", "mnths", "dyas") and Hindi / Hinglish.
_UNITS = {
    "day": r"d[a-z]{0,2}ys?|din|दिन(?:ों)?",
    "week": r"w[a-z]{0,2}ks?|hafte|hafton|सप्ताह|हफ़?्ते",
    "month": r"m[a-z]{0,3}ths?|mahin[ea]|mahino|महीने|महीनों|माह",
    "quarter": r"quarters?|qtrs?|तिमाही",
    "year": r"y[a-z]{0,2}rs?|saal|sal|वर्ष|साल|सालों",
}
_LAST = r"last|past|previous|prior|recent|trailing|pichh?le|pichhli|पिछले|पिछली|बीते|गत"
_ROLLING_RE = re.compile(
    rf"(?:{_LAST})\s+(\d+|{'|'.join(_NUMBER_WORDS)})?\s*({'|'.join(f'(?:{u})' for u in _UNITS.values())})"
    rf"(?![a-z])",
    re.IGNORECASE,
)
_OF_DATA_RE = re.compile(
    r"\b(?:of|in)\s+(?:the\s+)?(?:available\s+|latest\s+|recorded\s+)?data\b|\bavailable data\b|"
    r"\blatest data\b|\bdata available\b|\bdata ke\b|डेटा के|उपलब्ध डेटा",
    re.IGNORECASE,
)
_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3, "apr": 4, "april": 4,
    "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9,
    "september": 9, "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
_MON = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|" \
       r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_YEAR = r"(?:\s*,?\s*'?(20\d{2}|\d{2})\b)?"
_RANGE_RE = re.compile(rf"\b{_MON}{_YEAR}\s*(?:to|-|–|till|until|through|and)\s*{_MON}{_YEAR}(?![a-z])",
                       re.IGNORECASE)
_SINCE_RE = re.compile(rf"\b(?:since|from|after)\s+{_MON}{_YEAR}(?![a-z])", re.IGNORECASE)
_MONTH_RE = re.compile(rf"\b{_MON}{_YEAR}(?![a-z])", re.IGNORECASE)


def _unit_of(word: str) -> str:
    for unit, pattern in _UNITS.items():
        if re.fullmatch(pattern, word, re.IGNORECASE):
            return unit
    return "month"


def _year(raw: str | None) -> int | None:
    if not raw:
        return None
    y = int(raw)
    return y + 2000 if y < 100 else y


def _fmt(d: date) -> str:
    return f"{d.day} {d:%b %Y}"


def _span(start: date, end: date) -> str:
    return f"{_fmt(start)} – {_fmt(end - timedelta(days=1))}"


class TimeResolver:
    def resolve(self, text: str, today: date | None = None,
                bounds: tuple[date, date] | None = None) -> TimeResolution:
        today = today or date.today()
        lo, hi = bounds or data_bounds()
        t = (text or "").lower()

        # The anchor (exclusive end of "now"): today, or the day after the data ends.
        data_end = hi + timedelta(days=1)
        of_data = bool(_OF_DATA_RE.search(t))
        stale = today > data_end
        anchor = data_end if (of_data or stale) else today
        why = (f"The data ends on {_fmt(hi)}" if stale else "Measured back from the end of the data") \
            if anchor != today else None

        def done(start: date, end: date, label: str, shifted: bool = False) -> TimeResolution:
            return self._finalize(start, end, label, lo, hi,
                                  f"{why}, so this covers {_span(start, end)}." if shifted and why else None)

        # 1. Rolling windows: "last 6 months", "past 30 days", "pichhle 3 mahine".
        m = _ROLLING_RE.search(t)
        if m:
            raw_n, unit = m.group(1), _unit_of(m.group(2))
            word = m.group(0).split()[0].lower()
            # "last month" / "last year" (no number) are calendar periods, handled below;
            # "past month" / "recent week" / any number means a rolling window.
            if raw_n or unit in ("day", "week") or word not in ("last", "previous", "prior"):
                n = int(raw_n) if raw_n and raw_n.isdigit() else _NUMBER_WORDS.get((raw_n or "one").lower(), 1)
                delta = {"day": relativedelta(days=n), "week": relativedelta(weeks=n),
                         "month": relativedelta(months=n), "quarter": relativedelta(months=3 * n),
                         "year": relativedelta(years=n)}[unit]
                label = (f"last {n} {unit}s" if n != 1 else f"last {unit}") + (" of data" if anchor != today else "")
                return done(anchor - delta, anchor, label, shifted=True)

        # 2. Financial quarter / year: "Q2 2023-24", "FY2025-26".
        m = re.search(r"q(?:uarter)?\s*([1-4]).*?(20\d{2})\s*[-/]\s*(\d{2,4})", t)
        if m:
            q, fy = int(m.group(1)), int(m.group(2))
            return done(*_quarter_range(fy, q), f"Q{q} {fy}-{str(fy + 1)[-2:]}")
        m = re.search(r"(?:fy\s*)?(20\d{2})\s*[-/]\s*(\d{2,4})\b", t)
        if m:
            fy = int(m.group(1))
            return done(*_fy_range(fy), f"FY{fy}-{str(fy + 1)[-2:]}")

        # 3. Named months: ranges, "since April", single months.
        m = _RANGE_RE.search(t)
        if m:
            m1, y1, m2, y2 = _MONTHS[m.group(1)[:3]], _year(m.group(2)), _MONTHS[m.group(3)[:3]], _year(m.group(4))
            y2 = y2 or y1 or self._latest_year(m2, anchor)
            y1 = y1 or (y2 if m1 <= m2 else y2 - 1)
            start, end = date(y1, m1, 1), date(y2, m2, 1) + relativedelta(months=1)
            return done(start, end, f"{start:%b %Y} – {date(y2, m2, 1):%b %Y}")
        m = _SINCE_RE.search(t)
        if m:
            mo, y = _MONTHS[m.group(1)[:3]], _year(m.group(2))
            start = date(y or self._latest_year(mo, anchor), mo, 1)
            return done(start, anchor, f"since {start:%b %Y}", shifted=True)
        for m in _MONTH_RE.finditer(t):
            word, y = m.group(1), _year(m.group(2))
            # "may" is usually a verb: only a month with a year or after "in/of/for/during".
            if word == "may" and not y and not re.search(r"\b(in|of|for|during|from|till|until)\s+$",
                                                         t[: m.start()]):
                continue
            mo = _MONTHS[word[:3]]
            start = date(y or self._latest_year(mo, anchor), mo, 1)
            return done(start, start + relativedelta(months=1), f"{start:%B %Y}")

        # 4. A plain calendar year: "in 2025".
        m = re.search(r"\b(20\d{2})\b", t)
        if m and "quarter" not in t:
            y = int(m.group(1))
            return done(date(y, 1, 1), date(y + 1, 1, 1), str(y))

        # 5. Calendar periods relative to the anchor.
        ref = anchor - timedelta(days=1)  # the last day that counts as "now"
        if re.search(r"\b(last|previous) (financial )?year\b|pichhle saal|पिछले (साल|वर्ष)", t):
            fy = (ref.year if ref.month >= 4 else ref.year - 1) - 1
            return done(*_fy_range(fy), "last financial year", shifted=True)
        if re.search(r"\b(this|current) (financial )?year\b|is saal|इस (साल|वर्ष)", t):
            fy = ref.year if ref.month >= 4 else ref.year - 1
            return done(date(fy, 4, 1), anchor, "this financial year (to date)", shifted=True)
        if re.search(r"\b(year to date|ytd)\b", t):
            return done(date(ref.year, 1, 1), anchor, "year to date", shifted=True)
        if re.search(r"\b(last|previous) quarter\b|pichhli timahi|पिछली तिमाही", t):
            fy = ref.year if ref.month >= 4 else ref.year - 1
            cur_q = ((ref.month - 4) % 12) // 3 + 1
            q, fy = (cur_q - 1, fy) if cur_q > 1 else (4, fy - 1)
            return done(*_quarter_range(fy, q), f"last quarter (Q{q} {fy}-{str(fy + 1)[-2:]})", shifted=True)
        if re.search(r"\b(last|previous) month\b|pichhle mahine|पिछले महीने", t):
            first = date(ref.year, ref.month, 1) - relativedelta(months=1)
            return done(first, first + relativedelta(months=1), f"last month ({first:%B %Y})", shifted=True)
        if re.search(r"\b(this|current) month\b|\bmonth to date\b|\bmtd\b|is mahine|इस महीने", t):
            first = date(ref.year, ref.month, 1)
            return done(first, anchor, f"this month ({first:%B %Y}, to date)", shifted=True)
        if re.search(r"\b(this|current) week\b|is hafte|इस (सप्ताह|हफ़?्ते)", t):
            return done(anchor - timedelta(days=7), anchor, "the last 7 days", shifted=True)
        return TimeResolution(status="none")

    @staticmethod
    def _latest_year(month: int, anchor: date) -> int:
        """The most recent year in which `month` has started before the anchor."""
        return anchor.year if date(anchor.year, month, 1) < anchor else anchor.year - 1

    @staticmethod
    def _finalize(start: date, end: date, label: str, lo: date, hi: date,
                  note: str | None = None) -> TimeResolution:
        data_end = hi + timedelta(days=1)
        outside = end <= lo or start >= data_end
        if outside:
            note = (f"The requested period ({label}) is outside the available data, which runs from "
                    f"{_fmt(lo)} to {_fmt(hi)}.")
        elif start < lo or end > data_end:
            # Only part of the period holds data: say which part the answer covers.
            part = _span(max(start, lo), min(end, data_end))
            if not note or part not in note:
                edge = f"Data starts on {_fmt(lo)}" if start < lo else f"The data ends on {_fmt(hi)}"
                extra = f"{edge}, so the answer covers {part}."
                note = f"{note} {extra}" if note else extra
        return TimeResolution(status="resolved", start=start, end=end, label=label,
                              outside_data_window=outside, note=note)


_resolver: TimeResolver | None = None


def get_time_resolver() -> TimeResolver:
    global _resolver
    if _resolver is None:
        _resolver = TimeResolver()
    return _resolver
