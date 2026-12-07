"""Single- or multi-select for clarifying questions (app/graph/choice.py)."""
from __future__ import annotations

import pytest

from app.graph.choice import selection

MULTI = [
    ({"question": "Which specific details about the facilities are most important to see?", "dimension": "other",
      "options": ["Facility Type (e.g., Hospital, Clinic)", "Ownership Status (e.g., Government, Private)",
                  "Verification/Registration Status", "A combination of all available profile fields (as requested)"]},
     3),
    ({"question": "Which states should be compared?", "dimension": "breakdown",
      "options": ["Bihar", "Kerala", "Uttar Pradesh"]}, 3),
    ({"question": "Which document types do you want included?", "dimension": "filter",
      "options": ["Prescriptions", "Discharge summaries", "Lab reports", "All of the above"]}, 3),
    ({"question": "Which details should the list show?", "dimension": "metric",
      "options": ["Facility name", "District", "Ownership"]}, 3),
    ({"question": "Which specific details about the facilities are most important to see?", "about": "qualifier",
      "options": ["Facility type", "Ownership status", "Verification status", "A combination of all of these"]}, 3),
    ({"question": "What should the breakdown include?", "about": "breakdown",
      "options": ["State", "Facility type", "Both"]}, 2),
]

SINGLE = [
    {"question": "What should 'top' be based on?", "dimension": "metric",
     "options": ["Scan & Share transactions", "ABHA IDs created", "Records linked"]},
    {"question": "By 'North East', do you mean the region or the district?", "dimension": "geography",
     "options": ["North East region", "North East district (Delhi)"]},
    {"question": "Which Aurangabad?", "dimension": "grounding",
     "options": ["Aurangabad (Bihar)", "Chhatrapati Sambhajinagar (Maharashtra)"]},
    {"question": "Which district details do you want to see?", "dimension": "geography",
     "options": ["Hamirpur (Himachal Pradesh)", "Hamirpur (Uttar Pradesh)"]},
    {"question": "Which period should this cover?", "dimension": "period",
     "options": ["Last month", "Last 3 months", "All available data"]},
    {"question": "What counts as a 'high' failure rate?", "about": "qualifier",
     "options": ["Above 10%", "Above 20%", "Top 5 states"]},
    {"question": "Should inactive links be included?", "dimension": "filter", "options": ["Yes", "No"]},
    {"question": "Which document type should be counted?", "dimension": "filter",
     "options": ["Prescriptions", "Discharge summaries", "All document types"]},
    {"question": "Which measure do you want, both or one?", "dimension": "other", "options": ["Count", "Share", "Both"]},
]


@pytest.mark.parametrize("q,n", MULTI)
def test_multi_select(q, n):
    multi, opts = selection(q)
    assert multi and len(opts) == n
    assert not any(o.lower().startswith(("a combination", "all of the above", "both")) for o in opts)


@pytest.mark.parametrize("q", SINGLE)
def test_single_select_keeps_options(q):
    multi, opts = selection(q)
    assert not multi and opts == q["options"]
