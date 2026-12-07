"""Geography / LGD resolution.

Loads lgd_master.xlsx (states, districts, aliases, splits, normalization rules)
into in-memory lookups at startup and resolves free-text place names to LGD
codes. Handles:
  * the 8 normalization rules from the workbook,
  * common aliases / renamings (Orissa -> Odisha, etc.),
  * ambiguous district names shared across states (one clarifying question),
  * post-2011 district splits (surface the pre-split parent).

The ABDM tables key geography by LGD state_code/district_code (the same codes
this resolver returns), so resolving a place name to its LGD code lets the model
filter reliably regardless of any name-spelling differences.
"""
from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from openpyxl import load_workbook

from app.config import get_settings

logger = logging.getLogger(__name__)


# Devanagari (Hindi) names for states/UTs -> the English name used to look up the
# LGD code. _norm() keeps only Latin letters, so Hindi questions ("बिहार में …")
# need this separate whole-word scan. Districts are not covered (too many); the
# LLM still reads the raw question for those.
HINDI_STATE_NAMES: dict[str, str] = {
    "आंध्र प्रदेश": "Andhra Pradesh", "आन्ध्र प्रदेश": "Andhra Pradesh",
    "अरुणाचल प्रदेश": "Arunachal Pradesh", "असम": "Assam", "बिहार": "Bihar",
    "छत्तीसगढ़": "Chhattisgarh", "छत्तीसगढ": "Chhattisgarh", "गोवा": "Goa",
    "गुजरात": "Gujarat", "हरियाणा": "Haryana", "हरयाणा": "Haryana",
    "हिमाचल प्रदेश": "Himachal Pradesh", "झारखंड": "Jharkhand", "झारखण्ड": "Jharkhand",
    "कर्नाटक": "Karnataka", "केरल": "Kerala", "केरला": "Kerala",
    "मध्य प्रदेश": "Madhya Pradesh", "महाराष्ट्र": "Maharashtra", "मणिपुर": "Manipur",
    "मेघालय": "Meghalaya", "मिज़ोरम": "Mizoram", "मिजोरम": "Mizoram",
    "नागालैंड": "Nagaland", "नगालैंड": "Nagaland", "ओडिशा": "Odisha", "ओड़िशा": "Odisha",
    "उड़ीसा": "Odisha", "पंजाब": "Punjab", "राजस्थान": "Rajasthan", "सिक्किम": "Sikkim",
    "तमिलनाडु": "Tamil Nadu", "तमिल नाडु": "Tamil Nadu", "तेलंगाना": "Telangana",
    "त्रिपुरा": "Tripura", "उत्तर प्रदेश": "Uttar Pradesh", "उत्तराखंड": "Uttarakhand",
    "उत्तराखण्ड": "Uttarakhand", "पश्चिम बंगाल": "West Bengal",
    "अंडमान और निकोबार": "Andaman and Nicobar Islands", "अंडमान निकोबार": "Andaman and Nicobar Islands",
    "चंडीगढ़": "Chandigarh", "दादरा और नगर हवेली": "The Dadra And Nagar Haveli And Daman And Diu",
    "दादरा नगर हवेली": "The Dadra And Nagar Haveli And Daman And Diu", "दमन और दीव": "The Dadra And Nagar Haveli And Daman And Diu",
    "दिल्ली": "Delhi", "जम्मू और कश्मीर": "Jammu and Kashmir", "जम्मू कश्मीर": "Jammu and Kashmir",
    "लद्दाख": "Ladakh", "लक्षद्वीप": "Lakshadweep", "पुडुचेरी": "Puducherry", "पांडिचेरी": "Puducherry",
}
_DEVANAGARI = "\u0900-\u097F"
# District names made only of compass words — these collide with regions.
_DIRECTION_RE = re.compile(r"(?:(?:north|south|east|west|central|northeast|northwest|southeast|southwest)\s*)+")


@dataclass
class GeoMatch:
    level: str  # "state" | "district"
    lgd_code: int
    name: str  # canonical name
    state_code: int | None = None
    state_name: str | None = None
    # upper-cased name, a hint for matching any *_name text column
    name_in_data: str | None = None


@dataclass
class GeoResolution:
    """Result of resolving one place token."""

    status: str  # "resolved" | "ambiguous" | "not_found" | "split_parent"
    matches: list[GeoMatch] = field(default_factory=list)
    message: str | None = None  # clarifying question or note

    @property
    def resolved(self) -> GeoMatch | None:
        return self.matches[0] if self.status == "resolved" and self.matches else None


def _norm(text: str) -> str:
    """Apply the workbook's normalization rules (comparison form only)."""
    if text is None:
        return ""
    s = str(text).strip()
    s = re.sub(r"\s+", " ", s)  # collapse internal whitespace
    s = s.lower()
    s = s.replace("&", "and")
    s = re.sub(r"\([^)]*\)", "", s)  # strip parentheticals
    s = s.replace("-", " ")
    s = re.sub(r"\b(sri|shri|saint|st\.?|pt\.?)\b", "", s)  # honorifics
    s = re.sub(r"\b(district|dist\.?|distt\.?)\b", "", s)  # dist. suffix
    s = re.sub(r"[^a-z0-9 ]+", " ", s)  # drop punctuation (?, commas, etc.)
    s = re.sub(r"\s+", " ", s).strip()
    return s


class GeographyResolver:
    def __init__(self, workbook_path: Path) -> None:
        self.workbook_path = workbook_path
        # normalized state name/alias -> (code, canonical_name)
        self._state_by_name: dict[str, tuple[int, str]] = {}
        self._state_name_by_code: dict[int, str] = {}
        # normalized district name -> list of match dicts
        self._district_by_name: dict[str, list[dict]] = {}
        # normalized pre-split parent name -> note
        self._split_parents: dict[str, list[dict]] = {}
        self._loaded = False

    def places(self) -> dict[str, list]:
        """Every state, and every current district with its state (canonical
        LGD names only, no aliases) — for the input box's place suggestions."""
        self.load()
        states = sorted(set(self._state_name_by_code.values()))
        seen: dict[int, dict] = {}
        for entries in self._district_by_name.values():
            for e in entries:
                seen.setdefault(e["district_code"], {"name": e["district_name"], "state": e["state_name"]})
        districts = sorted(seen.values(), key=lambda d: (d["name"], d["state"]))
        return {"states": states, "districts": districts}

    # ---------- loading ----------
    def load(self) -> None:
        if self._loaded:
            return
        if not self.workbook_path.exists():
            raise FileNotFoundError(
                f"LGD master workbook not found at {self.workbook_path}. "
                "Set REFERENCE_DATA_DIR in .env."
            )
        wb = load_workbook(self.workbook_path, data_only=True, read_only=True)
        self._load_states(wb)
        self._load_districts(wb)
        self._load_aliases(wb)
        self._load_splits(wb)
        wb.close()
        self._loaded = True
        logger.info(
            "Geography loaded: %d states, %d district names",
            len(self._state_name_by_code),
            len(self._district_by_name),
        )

    @staticmethod
    def _rows_with_header(ws, header_keys: set[str]):
        """Yield dict rows, auto-detecting the header line (some sheets have a
        title row above the header)."""
        header = None
        for raw in ws.iter_rows(values_only=True):
            cells = [("" if c is None else str(c).strip()) for c in raw]
            if header is None:
                lowered = {c.lower() for c in cells}
                if header_keys & lowered:
                    header = [c.lower() for c in cells]
                continue
            if not any(cells):
                continue
            yield dict(zip(header, cells))

    def _load_states(self, wb) -> None:
        ws = wb["lgd_states"]
        for row in self._rows_with_header(ws, {"lgd_state_code", "lgd_state_name"}):
            code_raw = row.get("lgd_state_code", "")
            name = row.get("lgd_state_name", "")
            if not code_raw or not name:
                continue
            try:
                code = int(str(code_raw).lstrip("0") or "0")
            except ValueError:
                continue
            self._state_name_by_code[code] = name
            self._state_by_name[_norm(name)] = (code, name)
            for alt in str(row.get("common_alternate_names", "")).split(";"):
                alt = alt.strip()
                if alt:
                    self._state_by_name[_norm(alt)] = (code, name)

    def _load_districts(self, wb) -> None:
        ws = wb["lgd_districts"]
        for row in self._rows_with_header(
            ws, {"lgd_district_code", "lgd_district_name"}
        ):
            dcode_raw = row.get("lgd_district_code", "")
            dname = row.get("lgd_district_name", "")
            scode_raw = row.get("lgd_state_code", "")
            sname = row.get("lgd_state_name", "")
            if not dcode_raw or not dname or not _norm(dname):
                continue
            try:
                dcode = int(float(dcode_raw))
                scode = int(str(scode_raw).lstrip("0") or "0")
            except ValueError:
                continue
            entry = {
                "district_code": dcode,
                "district_name": dname,
                "state_code": scode,
                "state_name": sname,
            }
            self._district_by_name.setdefault(_norm(dname), []).append(entry)
            # also index the older / census name for traceability
            for alt_key in ("previous_name_2022", "census_2011_district_name"):
                alt = row.get(alt_key, "")
                if alt and _norm(alt) != _norm(dname):
                    self._district_by_name.setdefault(_norm(alt), []).append(entry)

    def _load_aliases(self, wb) -> None:
        if "common_aliases" not in wb.sheetnames:
            return
        ws = wb["common_aliases"]
        for row in self._rows_with_header(ws, {"alias_type", "source_name"}):
            atype = row.get("alias_type", "")
            source = row.get("source_name", "")
            code_raw = row.get("canonical_lgd_code", "")
            canonical = row.get("canonical_name", "")
            if atype == "state" and source and code_raw:
                try:
                    code = int(str(code_raw).lstrip("0") or "0")
                except ValueError:
                    continue
                name = self._state_name_by_code.get(code, canonical)
                self._state_by_name[_norm(source)] = (code, name)

    def _load_splits(self, wb) -> None:
        if "district_splits" not in wb.sheetnames:
            return
        ws = wb["district_splits"]
        for row in self._rows_with_header(ws, {"new_district_name", "parent_district_2011"}):
            parent = row.get("parent_district_2011", "")
            new = row.get("new_district_name", "")
            if not parent:
                continue
            # parent may be "A / B"
            for p in re.split(r"[/,]", parent):
                p = p.strip()
                if p:
                    self._split_parents.setdefault(_norm(p), []).append(
                        {"new_district": new, "state": row.get("state_name", "")}
                    )

    # ---------- resolution ----------
    def resolve(self, place: str) -> GeoResolution:
        self.load()
        key = _norm(place)
        if not key:
            return GeoResolution(status="not_found")

        # 1. state?
        if key in self._state_by_name:
            code, name = self._state_by_name[key]
            return GeoResolution(
                status="resolved",
                matches=[self._state_match(code, name)],
            )

        # 2. district?
        if key in self._district_by_name:
            entries = self._district_by_name[key]
            unique_states = {e["state_code"] for e in entries}
            if len(unique_states) > 1:
                opts = ", ".join(
                    sorted({f"{e['district_name']} in {e['state_name']}" for e in entries})
                )
                return GeoResolution(
                    status="ambiguous",
                    matches=[self._district_match(e) for e in entries],
                    message=f"There are multiple districts named "
                    f"'{place.strip()}' — {opts}. Which did you mean?",
                )
            return GeoResolution(
                status="resolved", matches=[self._district_match(entries[0])]
            )

        # 3. pre-split parent name?
        if key in self._split_parents:
            children = self._split_parents[key]
            names = ", ".join(sorted({c["new_district"] for c in children if c["new_district"]}))
            return GeoResolution(
                status="split_parent",
                message=(
                    f"'{place.strip()}' appears to be a pre-2011 parent district that "
                    f"has since been split into: {names}. Please query one of these, "
                    "or ask for the parent region explicitly."
                ),
            )

        return GeoResolution(status="not_found")

    def _state_match(self, code: int, name: str) -> GeoMatch:
        return GeoMatch(
            level="state",
            lgd_code=code,
            name=name,
            state_code=code,
            state_name=name,
            name_in_data=name.upper(),
        )

    def _district_match(self, entry: dict) -> GeoMatch:
        return GeoMatch(
            level="district",
            lgd_code=entry["district_code"],
            name=entry["district_name"],
            state_code=entry["state_code"],
            state_name=entry["state_name"],
            name_in_data=entry["district_name"].upper(),
        )

    def detect(self, text: str) -> list[GeoResolution]:
        """Scan free text for known state/district names and resolve them.

        States take precedence over districts on an exact phrase hit. Returns one
        GeoResolution per distinct place found (including any ambiguous ones).
        """
        self.load()
        norm_text = f" {_norm(text)} "
        results: list[GeoResolution] = []
        seen: set[str] = set()

        # States first (fewer, higher confidence). Skip very short aliases (2-letter
        # abbreviations like "UP", "AP", "MP") in free-text scanning — they collide
        # with common English words ("break-UP" -> "up" -> Uttar Pradesh). The full
        # state names still match; a user who types a bare abbreviation is handled by
        # the LLM reading the raw question.
        for key, (code, name) in self._state_by_name.items():
            if len(key) <= 2:
                continue
            if key and f" {key} " in norm_text and name not in seen:
                seen.add(name)
                results.append(
                    GeoResolution(status="resolved", matches=[self._state_match(code, name)])
                )

        # Hindi (Devanagari) state names, matched as whole words: "असम" must not
        # match inside "असमान".
        raw = unicodedata.normalize("NFC", text or "")
        if any("\u0900" <= ch <= "\u097f" for ch in raw):
            for hindi, english in HINDI_STATE_NAMES.items():
                hit = self._state_by_name.get(_norm(english))
                if not hit or hit[1] in seen:
                    continue
                pat = rf"(?<![{_DEVANAGARI}]){re.escape(unicodedata.normalize('NFC', hindi))}(?![{_DEVANAGARI}])"
                if re.search(pat, raw):
                    seen.add(hit[1])
                    results.append(
                        GeoResolution(status="resolved", matches=[self._state_match(*hit)])
                    )

        # Districts (skip if same token already matched a state). Longest phrase
        # wins: "North East" must not also yield the districts "North" and "East".
        state_keys = [k for k, (_, n) in self._state_by_name.items() if len(k) > 2 and n in seen]
        hits = sorted((k for k in self._district_by_name if k and f" {k} " in norm_text),
                      key=len, reverse=True)
        taken: list[str] = list(state_keys)
        for key in hits:
            if any(f" {key} " in f" {t} " for t in taken):
                continue
            taken.append(key)
            entries = self._district_by_name[key]
            label = entries[0]["district_name"]
            if label in seen:
                continue
            seen.add(label)
            res = self.resolve(label)
            if res.status not in ("resolved", "ambiguous"):
                continue
            # A district named only by compass words ("North East", "South") is weak
            # evidence unless its state is also mentioned: the user may mean a region.
            if _DIRECTION_RE.fullmatch(key) and not any(
                f" {_norm(e['state_name'])} " in norm_text for e in entries
            ):
                res = GeoResolution(status="uncertain", matches=res.matches, message=label)
            results.append(res)
        return results


_resolver: GeographyResolver | None = None


def get_geography() -> GeographyResolver:
    global _resolver
    if _resolver is None:
        settings = get_settings()
        _resolver = GeographyResolver(settings.reference_dir / "lgd_master.xlsx")
    return _resolver
