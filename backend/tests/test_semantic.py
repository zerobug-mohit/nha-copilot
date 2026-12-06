from datetime import date

from app.semantic.geography import get_geography
from app.semantic.time_resolver import get_time_resolver


def test_aurangabad_is_ambiguous():
    r = get_geography().resolve("Aurangabad")
    assert r.status == "ambiguous"
    assert "which did you mean" in (r.message or "").lower()


def test_state_resolves_to_lgd_code():
    r = get_geography().resolve("Bihar")
    assert r.status == "resolved"
    assert r.resolved is not None
    assert r.resolved.state_code == 10  # Bihar LGD code


def test_alias_orissa_to_odisha():
    r = get_geography().resolve("Orissa")
    assert r.status == "resolved"
    assert "odisha" in r.resolved.name.lower()


def test_detect_finds_state_in_sentence():
    hits = get_geography().detect("How many facilities are registered in Gujarat?")
    names = {m.name for r in hits for m in r.matches}
    assert any("gujarat" in n.lower() for n in names)


BOUNDS = (date(2026, 1, 1), date(2026, 7, 10))  # the sample data's first and last day
STALE = date(2026, 12, 6)  # today, well after the data ends


def _r(text, today=STALE):
    return get_time_resolver().resolve(text, today=today, bounds=BOUNDS)


def test_rolling_window_of_data_anchors_to_the_end_of_the_data():
    for q in ("last 6 months of data", "last 6 minths of data", "last six months", "पिछले 6 महीने",
              "pichhle 6 mahine"):
        tr = _r(q)
        assert (tr.start, tr.end) == (date(2026, 1, 11), date(2026, 7, 11)), q
        assert "10 Jul 2026" in tr.note


def test_rolling_window_counts_back_from_today_when_data_is_current():
    tr = _r("last 6 months", today=date(2026, 7, 6))
    assert (tr.start, tr.end, tr.note) == (date(2026, 1, 6), date(2026, 7, 6), None)
    tr = _r("last 6 months of data", today=date(2026, 7, 6))
    assert tr.end == date(2026, 7, 11)  # "of data" always means the end of the data


def test_calendar_periods_and_named_months():
    assert (_r("last month").start, _r("last month").end) == (date(2026, 6, 1), date(2026, 7, 1))
    assert (_r("past 30 days").start, _r("past 30 days").end) == (date(2026, 6, 11), date(2026, 7, 11))
    assert (_r("Jan to Mar 2026").start, _r("Jan to Mar 2026").end) == (date(2026, 1, 1), date(2026, 4, 1))
    assert (_r("since April").start, _r("since April").end) == (date(2026, 4, 1), date(2026, 7, 11))
    assert _r("in March").start == date(2026, 3, 1)
    assert _r("may I see facilities by state").status == "none"  # "may" the verb


def test_partial_coverage_is_stated():
    assert "Data starts on 1 Jan 2026" in _r("last year").note


def test_quarter_range_and_window_flag():
    tr = get_time_resolver().resolve("Q2 2023-24", today=date(2026, 7, 6), bounds=BOUNDS)
    assert tr.start == date(2023, 7, 1)
    assert tr.end == date(2023, 10, 1)
    assert tr.outside_data_window  # 2023 is before the ABDM data window


def test_2026_year_in_window():
    tr = get_time_resolver().resolve("in 2026", today=date(2026, 7, 6), bounds=BOUNDS)
    assert tr.start == date(2026, 1, 1)
    assert not tr.outside_data_window


def test_last_month_resolves():
    tr = get_time_resolver().resolve("last month", today=date(2026, 6, 15), bounds=BOUNDS)
    assert tr.status == "resolved"
    assert tr.start == date(2026, 5, 1)
    assert tr.end == date(2026, 6, 1)


def test_hindi_state_names_resolve():
    from app.nl_to_sql.pipeline import resolve_entities

    geo = resolve_entities("बिहार में कितने ABHA बनाए गए?")["geography"]
    assert [(g["name"], g["lgd_code"]) for g in geo] == [("Bihar", 10)]
    two = {g["lgd_code"] for g in resolve_entities("आंध्र प्रदेश और उत्तर प्रदेश की तुलना")["geography"]}
    assert two == {28, 9}


def test_hindi_state_match_is_whole_word():
    from app.nl_to_sql.pipeline import resolve_entities

    # "असमान" (unequal) must not match "असम" (Assam)
    assert resolve_entities("असमान वितरण वाले जिले")["geography"] == []


def test_every_hindi_name_maps_to_a_real_state():
    from app.semantic.geography import HINDI_STATE_NAMES, _norm, get_geography

    g = get_geography()
    g.load()
    assert all(_norm(e) in g._state_by_name for e in HINDI_STATE_NAMES.values())
