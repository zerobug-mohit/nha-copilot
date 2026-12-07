"""Single- or multi-select for each clarifying question (decided in code).

The model writes the questions and options; this decides, deterministically,
whether the options exclude each other (pick one) or combine (pick any). It
never changes the question, so how the tool asks and answers is unchanged.

Multi-select only with a clear signal, single-select otherwise:
  * never for dimensions whose options are exclusive by nature: which place
    (geography, grounding), which period, what a word means (metric, qualifier,
    ranking, base, threshold);
  * the model offered a catch-all option ("A combination of all…", "All of the
    above", "Both"): the options combine, and the catch-all is dropped because
    picking several now does its job;
  * or the question asks which of several things to include, show or compare
    ("Which details do you want to see?", "Which states should be compared?").

The answer comes back as one plain phrase ("Facility type and Ownership
status"), which the next steps read like any typed answer.
"""
from __future__ import annotations

import re

# Always one choice: which place, which period.
_PLACE_TIME_DIMS = {"geography", "grounding", "period", "time", "date"}
# Options are exclusive by nature for these dimensions.
_EXCLUSIVE_DIMS = {"geography", "grounding", "period", "time", "date", "metric", "measure",
                   "qualifier", "ranking", "base", "threshold"}

# "A combination of all available profile fields", "All of the above", "Both", "All of these".
_CATCH_ALL_RE = re.compile(
    r"^\s*(all\s+of\s+(the\s+)?(above|these|them)|both(\s+of\s+(these|them))?|everything|"
    r"(a\s+)?combination\s+of\b.*|all\s+(available\s+)?(fields|details|columns|attributes|information|"
    r"profile\s+fields|of\s+the\s+options)\b.*|any\s+of\s+(these|them))\s*(\(.*\))?\s*[.!]?\s*$", re.I)

# The question asks which things (plural) to include / show / compare.
_PLURAL_PICK_RE = re.compile(
    r"\b(which|what)\s+(specific\s+|other\s+|additional\s+)?(details|fields|columns|attributes|information|"
    r"data\s+points|metrics|measures|indicators|types|categories|kinds|states|districts|document\s+types|"
    r"records|breakdowns|dimensions|aspects|facility\s+types|ownership\s+types)\b"
    r"|\b(select|choose|pick)\s+(all|any|one\s+or\s+more)\b|\b(all\s+that\s+apply|one\s+or\s+more)\b", re.I)
_INCLUDE_VERB_RE = re.compile(r"\b(see|show\w*|includ\w*|display\w*|add\w*|compar\w*|list\w*|cover\w*|view\w*|want\w*|need\w*)\b", re.I)

# Which details / fields to show: display content, not a definition, even when
# the model tagged the question as a metric, qualifier or similar.
_SHOW_FIELDS_RE = re.compile(r"\b(details|fields|columns|attributes|information|data\s+points)\b", re.I)

# Wording that asks for one meaning even under an open dimension.
_ONE_MEANING_RE = re.compile(
    r"\b(do\s+you\s+mean|which\s+one|what\s+does\b.*\bmean|what\s+should\b.*\bmean|define[sd]?\b|"
    r"defin(ition|ed)\s+of|counts?\s+as|threshold|cut-?off|by\s+what|ranked\s+by|measured\s+by|"
    r"which\s+(measure|metric)\b|over\s+what\s+period)", re.I)


def selection(question: dict) -> tuple[bool, list[str]]:
    """(multi_select, options) for one clarifying question."""
    text = str(question.get("question") or "")
    options = [str(o) for o in (question.get("options") or []) if str(o).strip()]
    dim = str(question.get("dimension") or question.get("about") or "").lower()
    # Place and period are always one choice; a word-meaning tag (metric, qualifier, …)
    # yields to a question that is really about which details or fields to show.
    shows_fields = bool(_SHOW_FIELDS_RE.search(text) and _INCLUDE_VERB_RE.search(text))
    exclusive = dim in _PLACE_TIME_DIMS or (dim in _EXCLUSIVE_DIMS and not shows_fields)
    if len(options) < 2 or exclusive or _ONE_MEANING_RE.search(text):
        return False, options
    catch_all = [o for o in options if _CATCH_ALL_RE.match(o)]
    rest = [o for o in options if o not in catch_all]
    if catch_all and len(rest) >= 2:
        return True, rest
    if _PLURAL_PICK_RE.search(text) and _INCLUDE_VERB_RE.search(text) and len(rest) >= 2:
        return True, rest
    return False, options
