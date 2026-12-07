"""Grounding tests — offline, with an injected data profile and a scripted LLM."""
from __future__ import annotations

import pytest

from app.graph import grounding as G
from app.semantic import profile as P

NE = ["Arunachal Pradesh", "Assam", "Manipur", "Meghalaya", "Mizoram", "Nagaland", "Sikkim", "Tripura"]
OTHER = ["Bihar", "Odisha", "Kerala", "Tamil Nadu", "Karnataka", "Andhra Pradesh", "Telangana",
         "Uttar Pradesh", "West Bengal", "Rajasthan", "Gujarat", "Maharashtra"]


def _text(values=None, distinct=None):
    return {"distinct": distinct or len(values or {}), "values": values}


PROFILE = {"built_at": 0, "tables": {
    "facility_registry": {"rows": 130_000, "columns": {}, "dates": {}, "text": {
        "facility_ownership": _text({"P": 84102, "G": 45300, "PP": 599}),
        "facility_type_name": _text({"Pharmacy": 44133, "Hospital": 21926, "Sub Centre": 13281}),
        "facility_name": _text(None, 113_000)}},
    "professionals_registry": {"rows": 63_910, "columns": {}, "dates": {}, "text": {
        "hpr_type": _text({"d": 38399, "n": 25361, "p": 150})}},
    "scan_pay": {"rows": 45_950, "columns": {}, "dates": {}, "text": {
        "payment_status": _text({"SUCCESS": 38977, "Pending": 888, "PENDING": 192, "FAIL": 2046})}},
    "scan_share": {"rows": 570_000, "columns": {}, "dates": {}, "text": {
        "facility_ownership_desc": _text({"Government": 560412, "Private": 9888, "Public-Private-Partnership": 58}),
        "facility_name": _text(None, 16_573)}},
    "state_district_master": {"rows": 783, "columns": {}, "dates": {}, "text": {
        "state_name": _text({n: 10 for n in NE + OTHER})}},
}}


class LLM:
    """Scripted per schema_name."""

    def __init__(self, **script):
        self.script, self.calls = script, []

    def generate_json(self, system_prompt, user_prompt, schema=None, schema_name="response"):
        self.calls.append((schema_name, user_prompt))
        return self.script.get(schema_name, {})


@pytest.fixture(autouse=True)
def profile(monkeypatch):
    P.set_profile(PROFILE)
    monkeypatch.setattr(P, "search_values",
                        lambda t, c, term, limit=8: [("AIIMS Patna", 9), ("AIIMS Bhopal", 5)]
                        if "AIIMS" in term.upper() and c == "facility_name" else [])
    yield
    P.set_profile(None)


def _empty():
    return {"places": [], "categories": [], "names": [], "unclear": []}


# ---------------------------------------------------------------- candidates
def test_candidates_use_code_meanings_plurals_and_all_spellings():
    c = G.candidates("How many doctors and government pharmacies with pending payments?")
    assert ("professionals_registry", "hpr_type", "d") in [(m.table, m.column, m.value) for m in c["doctors"]]
    assert any(m.column == "facility_ownership" and m.value == "G" for m in c["government"])
    assert any(m.value == "Pharmacy" for m in c["pharmacies"])
    assert {m.value for m in c["pending"]} == {"Pending", "PENDING"}


# ---------------------------------------------------------------- verify
def test_region_maps_to_member_state_codes():
    out = _empty() | {"places": [{"text": "north east", "states": NE, "explanation": "NE states"}]}
    filters, asks, _ = G.verify(out, set(), len(NE + OTHER))
    assert not asks
    assert filters[0]["kind"] == "geography"
    assert filters[0]["codes"] == sorted([12, 18, 14, 17, 15, 13, 11, 16])
    assert filters[0]["sql"].startswith("state_code IN (11, 12, 13, 14, 15, 16, 17, 18)")


def test_all_states_is_a_breakdown_not_a_filter():
    out = _empty() | {"places": [{"text": "state", "states": NE + OTHER}]}
    filters, asks, _ = G.verify(out, set(), len(NE + OTHER))
    assert filters == [] and asks == []


def test_invented_value_is_rejected_and_closest_real_values_offered():
    out = _empty() | {"categories": [{"text": "pendng", "column": "scan_pay.payment_status",
                                      "values": ["Awaiting"]}]}
    filters, asks, _ = G.verify(out, set(), 20)
    assert filters == []
    assert "Pending" in asks[0]["options"] and asks[0]["options"][-1] == "Ignore it"


def test_category_expands_to_every_stored_spelling():
    out = _empty() | {"categories": [{"text": "pending", "column": "scan_pay.payment_status",
                                      "values": ["Pending"]}]}
    filters, _, _ = G.verify(out, set(), 20)
    assert filters[0]["values"] == ["PENDING", "Pending"]
    assert filters[0]["sql"].startswith("payment_status IN ('PENDING', 'Pending')")


def test_filter_keeping_every_row_is_dropped():
    out = _empty() | {"categories": [{"text": "facilities", "column": "scan_share.facility_ownership_desc",
                                      "values": ["Government", "Private"]}]}
    filters, asks, _ = G.verify(out, set(), 20)
    assert filters == [] and asks == []


def test_name_becomes_table_independent_search():
    out = _empty() | {"names": [{"text": "AIIMS", "search": "AIIMS"}]}
    filters, _, _ = G.verify(out, set(), 20)
    assert filters[0]["kind"] == "name" and "LIKE '%AIIMS%'" in filters[0]["sql"]
    assert "AIIMS Patna" in filters[0]["label"]


def test_same_phrase_in_two_columns_merges_into_one_filter():
    merged = G._merge([G._value_filter("government", "facility_registry.facility_ownership", ["G"]),
                       G._value_filter("government", "scan_share.facility_ownership_desc", ["Government"])])
    assert len(merged) == 1
    assert "facility_ownership = 'G'" in merged[0]["sql"]
    assert "facility_ownership_desc = 'Government'" in merged[0]["sql"]


# ---------------------------------------------------------------- ground()
def test_place_the_model_missed_is_expanded_by_a_focused_call():
    llm = LLM(grounding=_empty(), region={"variants": [{"label": "NE Council states", "states": NE}]})
    # A region NOT defined in GOVERNANCE.md §11 is expanded by a focused model call.
    g = G.ground("how many abha ids are made in the hill states of the east?", "", {"geography": []}, llm,
                 {"geography": "hill states of the east"})
    assert g["filters"][0]["codes"] == list(range(11, 19))
    assert [n for n, _ in llm.calls] == ["grounding", "region"]


def test_disputed_region_becomes_a_question_with_variants():
    south = ["Andhra Pradesh", "Karnataka", "Kerala", "Tamil Nadu", "Telangana"]
    llm = LLM(grounding=_empty(), region={"variants": [
        {"label": "5 southern states", "states": south},
        {"label": "with Odisha", "states": south + ["Odisha"]}]})
    g = G.ground("ABHA created in south india", "", {"geography": []}, llm, {"geography": "South India"})
    assert g["filters"] == []
    assert g["ambiguities"][0]["question"].startswith("Which states should")
    assert len(g["ambiguities"][0]["options"]) == 2


def test_unknown_place_is_asked_not_silently_dropped():
    llm = LLM(grounding=_empty(), region={"variants": []})
    g = G.ground("ABHA in Atlantis", "", {"geography": []}, llm, {"geography": "Atlantis"})
    assert g["filters"] == [] and "couldn't match" in g["ambiguities"][0]["question"]


def test_nationwide_or_breakdown_geography_needs_nothing():
    llm = LLM(grounding=_empty())
    for geo in ("All India (default)", "By state", "Each state", ""):
        g = G.ground("ABHA by state", "", {"geography": []}, llm, {"geography": geo})
        assert g["filters"] == [] and g["ambiguities"] == []
    assert all(n == "grounding" for n, _ in llm.calls)


def test_code_meaning_is_added_even_if_the_model_drops_it():
    g = G.ground("How many doctors are registered?", "", {"geography": []}, LLM(grounding=_empty()), {})
    assert g["filters"][0]["sql"].startswith("hpr_type = 'd'")


def test_already_resolved_place_is_not_repeated():
    llm = LLM(grounding=_empty() | {"places": [{"text": "Bihar", "states": ["Bihar"]}]})
    g = G.ground("ABHA in Bihar", "", {"geography": [{"level": "state", "lgd_code": 10, "state_code": 10,
                                                      "name": "Bihar"}]}, llm, {"geography": "Bihar"})
    assert g["filters"] == [] and g["ambiguities"] == []


def test_filters_block_for_prompts():
    block = G.filters_block({"filters": [G._geo_filter("north east", [
        {"level": "state", "code": 18, "name": "Assam", "state_code": 18}])]})
    assert block.startswith("GROUNDED FILTERS") and "state_code IN (18)" in block
    assert G.filters_block({}) == ""


def test_region_named_after_india_is_not_mistaken_for_nationwide():
    for geo in ("South India", "North-East India", "central india"):
        assert not G._NO_PLACE_RE.search(geo)
    for geo in ("India", "All India (default)", "Pan-India", "whole india"):
        assert G._NO_PLACE_RE.search(geo)


def test_exact_stored_value_beats_the_models_weaker_choice():
    # "pharmacies" IS a stored facility type; the model's 'p' (pharmacist) loses.
    out = _empty() | {"categories": [{"text": "pharmacies", "column": "professionals_registry.hpr_type",
                                      "values": ["p"]}]}
    filters, _, _ = G.verify(out, set(), 20)
    assert filters[0]["column"] == "facility_type_name" and filters[0]["values"] == ["Pharmacy"]


def test_entity_words_are_never_filters():
    out = _empty() | {"categories": [{"text": "bridge", "column": "bridge_integrator.updated_by",
                                      "values": ["nha_bridge_admin"]}]}
    assert G.verify(out, set(), 20) == ([], [], [])
    assert "bridge" not in G.candidates("Which bridge has the most links?")


def test_name_already_grounded_is_not_treated_as_a_place():
    llm = LLM(grounding=_empty() | {"names": [{"text": "AIIMS", "search": "AIIMS"}]},
              region={"variants": [{"label": "Delhi", "states": ["Bihar"]}]})
    g = G.ground("Scan & Share at AIIMS facilities", "", {"geography": []}, llm, {"geography": "AIIMS facilities"})
    assert [f["kind"] for f in g["filters"]] == ["name"]
    assert "region" not in [n for n, _ in llm.calls]


def test_phrase_the_user_never_wrote_is_dropped():
    out = _empty() | {"categories": [
        {"text": "pharmacies", "column": "facility_registry.facility_type_name", "values": ["Pharmacy"]},
        {"text": "pharmacists", "column": "professionals_registry.hpr_type", "values": ["p"]}]}
    filters, _, _ = G.verify(out, set(), 20, {}, "How many pharmacies are registered?")
    assert [f["column"] for f in filters] == ["facility_type_name"]


def test_value_with_no_evidence_for_the_phrase_is_not_enforced():
    # "AIIMS" → 'Government' is world knowledge, not evidence from the data or glossary.
    out = _empty() | {"categories": [{"text": "AIIMS", "column": "scan_share.facility_ownership_desc",
                                      "values": ["Government"]}]}
    assert G.verify(out, set(), 20, {}, "Scan & Share at AIIMS facilities")[0] == []
    # A code reached through its documented meaning is evidence.
    out = _empty() | {"categories": [{"text": "doctors", "column": "professionals_registry.hpr_type",
                                      "values": ["d"]}]}
    assert G.verify(out, set(), 20, {}, "How many doctors?")[0][0]["values"] == ["d"]


def test_measure_column_stems_are_not_filters():
    P.set_profile({"tables": dict(PROFILE["tables"], linked_trend={
        "rows": 1, "columns": {"prescription_count": "INT64"}, "dates": {}, "text": {}})})
    assert G._is_measure_phrase("Prescriptions")
    out = _empty() | {"categories": [{"text": "Prescriptions", "column": "scan_pay.payment_status",
                                      "values": ["SUCCESS"]}]}
    assert G.verify(out, set(), 20, {}, "prescriptions linked in Andhra Pradesh") == ([], [], [])


def test_grain_question_only_where_rows_repeat_an_entity_and_no_measure():
    P.set_profile({"tables": {
        "linked_facility": {"rows": 187_388, "dates": {}, "columns": {"hip_id": "STRING", "active": "STRING"},
                            "text": {"hip_id": {"distinct": 143_894, "values": None}}},
        "scan_share": {"rows": 570_000, "dates": {}, "columns": {"hip_id": "STRING", "counts": "INT64"},
                       "text": {"hip_id": {"distinct": 16_946, "values": None}}}}})
    q = G.grain_question("linked_facility", "How many active facility-bridge links are there?")
    assert q["question"].startswith("Should I count every link, or each facility once?")
    assert q["options"][0].startswith("Every link")
    for said in ("How many facilities are linked to a bridge?", "How many distinct links?", "Show links by bridge"):
        assert G.grain_question("linked_facility", said) is None
    assert G.grain_question("scan_share", "How many Scan & Share transactions?") is None


def test_name_filter_names_the_columns_that_hold_the_name():
    f = G._name_filter("AIIMS", "AIIMS")
    assert "scan_share.facility_name" in f["sql"] and "no join is needed" in f["sql"]


def test_identifier_used_as_mention_is_recovered_and_merged():
    cands = {"pending": [P.ValueMatch("scan_pay", "payment_status", "Pending", 3, 1.0, "exact")]}
    assert G._phrase_for("scan_pay.payment_status", ["Pending"], cands, "how many pending payments") == "pending"


def test_swapped_fields_are_repaired_and_a_grounded_phrase_is_never_asked():
    # Gemma emitted a broken duplicate ("text" = column, "column" = value) beside the right one.
    out = _empty() | {"categories": [
        {"text": "professionals_registry.hpr_type", "column": "d", "values": ["d"]},
        {"text": "doctors", "column": "professionals_registry.hpr_type", "values": ["d"]}]}
    filters, asks, notes = G.verify(out, set(), 20, {}, "How many doctors are registered in Kerala?")
    assert {f["column"] for f in filters} == {"hpr_type"} and asks == [] and notes == []
    assert G._repair_column("doctors", "d", ["d"]) == "professionals_registry.hpr_type"


def test_model_questions_settled_by_the_question_or_data_are_dropped():
    g = {"filters": [{"mention": "pharmacies", "kind": "value", "label": "“pharmacies” → facility_type_name = 'Pharmacy'"}]}
    q = "How many pharmacies are registered?"
    # 1. how many rows to show
    assert G.settled({"question": "Do you want to see the top 10 states, or a list of all states?",
                      "options": ["Top 10", "All states"]}, "Which state has the most transactions?", None, False)
    # 2. rows vs unique only when the data has repeating rows
    rows_q = {"question": "Count the registrations (records) or the unique individuals?", "options": ["a", "b"]}
    assert G.settled(rows_q, q, g, False)
    # 3. the meaning of a phrase already matched to an exact stored value
    assert G.settled({"question": "Registered facilities that are pharmacies, or pharmacists?",
                      "options": ["Facilities", "Pharmacists"]}, q, g, False)
    # Kept: a real metric question when nothing is counted yet.
    metric_q = {"question": "Which metric do you want to compare?", "options": ["Scan & Share", "ABHA"]}
    assert G.settled(metric_q, "Compare government and private", g, False) is None
    assert G.settled({"question": "What metric defines 'top'?", "options": ["Scan & Share transactions",
                      "ABHA created"]}, "Show me the top facilities", None, False) is None


def test_optional_filter_offer_is_settled_but_metric_choice_is_not():
    q = {"question": "Should I aggregate across all facilities, or filter by a specific type (e.g. only government)?",
         "options": ["All facilities", "Government only"], "dimension": "filter"}
    assert G.settled(q, "How many prescriptions were linked in Andhra Pradesh?", None, False)
    m = {"question": "Which metric?", "options": ["All Scan & Share transactions", "ABHA"], "dimension": "metric"}
    assert G.settled(m, "Show me usage in Bihar", None, False) is None


def test_count_modifiers_are_the_words_restricting_the_counted_thing():
    assert G.count_modifiers("How many Ayush wellness spa facilities are registered?") == ["ayush wellness spa"]
    assert G.count_modifiers("How many government facilities are registered?") == ["government"]
    assert G.count_modifiers("How many doctors are registered in Kerala?") == []        # the entity itself
    assert G.count_modifiers("How many ABHA IDs were created in Bihar?") == []          # measure words
    assert G.count_modifiers("Which state has the most Scan & Share transactions?") == []


def test_unmatched_modifier_is_asked_never_silently_dropped():
    asks, notes = [], []
    G._modifiers_covered("How many wellness spa facilities are registered?", "", [], {}, asks, notes)
    assert asks and "wellness spa" in asks[0]["question"] or notes


def test_word_form_of_a_stored_value_is_grounded_not_asked():
    P.set_profile({"tables": dict(PROFILE["tables"], pay={"rows": 10, "columns": {}, "dates": {}, "text": {
        "payment_status": _text({"SUCCESS": 8, "FAILED": 1, "FAILURE": 1})}})})
    assert P.stem("successful") == P.stem("success")
    filters, asks, notes = [], [], []
    G._modifiers_covered("What is the total amount of successful payments?", "", filters, {}, asks, notes)
    assert {v for f in G._merge(filters) for v in f["values"]} == {"SUCCESS"} and not asks


def test_how_many_settles_count_versus_amount():
    q = {"question": "The number of transactions, or the total amount?", "options": ["Number", "Total amount"]}
    assert G.settled(q, "How many Scan & Pay transactions are pending?", None, False)
    assert G.settled(q, "Show Scan & Pay for pending", None, False) is None


def test_interpretation_that_cannot_hold_a_grounded_value_is_challenged():
    g = {"filters": [{"mention": "pharmacies", "kind": "value", "alts": [
        {"column": "facility_type_name", "values": ["Pharmacy"], "tables": ["facility_registry"]}]}]}
    words = {"professionals_registry": ("professional",), "facility_registry": ("facilit",)}
    msg = G.interpretation_conflict("Number of registered health professionals (pharmacists)", g, words)
    assert msg and "facility_registry" in msg and "facility_type_name = 'Pharmacy'" in msg
    assert G.interpretation_conflict("Number of pharmacy facilities", g, words) is None


def test_standard_region_comes_from_governance_not_the_model():
    class NoLLM:
        def generate_json(self, *a, **k):
            raise AssertionError("a governance-defined region must not ask the model")
    for name in ("north east", "North-East states", "northeast india", "NE states"):
        v = G.expand_region(name, NoLLM())
        assert v[0]["label"] == "North East" and len(v[0]["places"]) == 8
    assert {p["name"] for p in G.expand_region("north east", NoLLM())[0]["places"]} >= {"Sikkim", "Assam"}


def test_count_of_a_named_thing_settles_the_measure():
    q = {"question": "ABHA IDs created by facilities, or by health professionals?",
         "options": ["Facilities", "Health professionals"], "dimension": "metric"}
    assert G.settled(q, "how many abha ids are made in north east?", None, False)
    top = {"question": "What metric defines 'top'?", "options": ["Scan & Share", "ABHA"], "dimension": "metric"}
    assert G.settled(top, "Show me the top facilities", None, False) is None   # no count: keep


def test_region_or_district_is_asked_even_when_the_model_picked_the_region():
    unc = {"geography": [], "uncertain_geography": [{"text": "North East", "candidates": ["North East, Delhi"]}]}
    model_says_region = _empty() | {"places": [{"text": "north east", "states": NE}]}
    g = G.ground("How many ABHA IDs were created in north east?", "", unc, LLM(grounding=model_says_region))
    assert g["ambiguities"] and "region or the district" in g["ambiguities"][0]["question"]
    assert not [f for f in g["filters"] if f["kind"] == "geography"]
    # The user's own words settle it: no question.
    g = G.ground("north east states mein kitne ABHA bane?", "", unc, LLM(grounding=model_says_region))
    assert not g["ambiguities"] and g["filters"][0]["codes"] == list(range(11, 19))


def test_how_many_without_breakdown_settles_total_versus_split():
    q = {"question": "Should I aggregate by facility or show a single state-level total?",
         "options": ["By facility", "Single total"], "dimension": "breakdown"}
    assert G.settled(q, "How many prescriptions were linked in Andhra Pradesh?", None, False)
    assert G.settled(q, "How many prescriptions per district in Andhra Pradesh?", None, False) is None


def test_metric_question_offering_only_the_named_product_is_settled_whatever_the_label():
    q = "Which districts of Bihar have less than 1% of Bihar's ABHA IDs?"
    for about in ("other", "qualifier", "scope", ""):
        amb = {"question": "What specific metric should define 'ABHA IDs'? The count from ABHA ID creation "
                           "data or another source?",
               "options": ["Count from ABHA ID creation data", "Another source"], "about": about,
               "dimension": "other"}
        assert G.settled(amb, q, None, False), about


def test_metric_word_questions_with_real_choices_are_kept():
    # thresholds / comparisons are real choices even if they name the same product
    low = {"question": "What metric defines 'low' ABHA creation?",
           "options": ["Below the national average of ABHA creation", "Bottom 5 states by ABHA IDs"],
           "about": "qualifier", "dimension": "other"}
    assert G.settled(low, "Which states have low ABHA creation?", None, False) is None
    # different products are a real measure choice
    usage = {"question": "Which measure of usage?", "options": ["Scan & Share transactions", "ABHA IDs created"],
             "about": "other", "dimension": "other"}
    assert G.settled(usage, "Show usage in Bihar", None, False) is None
    # the question names no product: nothing to settle
    top = {"question": "What metric defines 'top'?", "options": ["Records linked", "Another measure"],
           "about": "other", "dimension": "other"}
    assert G.settled(top, "Show me the top facilities", None, False) is None
