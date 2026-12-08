"""Report Builder metric catalogue: vetted SQL templates, one per metric.

Every figure on a report comes from these templates (or from a custom metric
the user confirmed through the chat pipeline); the model never computes one.
Definitions follow GOVERNANCE.md and the chat evals' gold queries:

  ABHA IDs created          SUM(overall_count)        ABHA table, created_date (DATE)
  facilities verified       COUNT(DISTINCT hfr_id)    facility registry, verified_date (DATE)
  professionals registered  SUM(registered_count)     HPR, created_date (DATE)
  records linked            SUM(record_linked_count)  linking, created_date (DATETIME)
  Scan & Share              SUM(counts)               date_created (DATETIME)
  Scan & Pay transactions   SUM(facility_count)       date_created (DATE)
  Scan & Pay amount         SUM(payment_amount)
  active facility links     COUNTIF(active = 't')     current state (no period)

State names come from a de-duplicated state map (one row per state), never the
raw district master, so sums cannot fan out. Coded values are shown as words.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Callable

from app.config import get_settings


@dataclass(frozen=True)
class Params:
    start: date          # inclusive
    end: date            # exclusive
    state_code: int | None = None
    grain: str = "month"  # day | week | month (trends)


@dataclass(frozen=True)
class Metric:
    id: str
    category: str
    title: str
    explainer: str                 # what it counts, in plain words, with caveats
    shape: str                     # value | trend | ranking | mix
    unit: str                      # count | rupees | percent
    charts: tuple[str, ...]        # first is the default
    table: str                     # table_map key (data coverage)
    date_col: str | None           # None: current state, not period-bound
    state_col: str | None          # None: cannot be scoped to a state
    min_role: str = "viewer"
    measure: str = ""              # label of the value column
    sql: Callable[[Params], str] = field(default=lambda p: "", repr=False, compare=False)
    post: Callable[[list[dict]], list[dict]] | None = field(default=None, repr=False, compare=False)
    top_n: int | None = None       # rankings cut to the top N (stated on the block)
    additive: bool = True          # values of rows add up (totals, shares); False for averages, rates


# --------------------------------------------------------------------------- helpers
def _t(key: str) -> str:
    return get_settings().table_ref(key)


_DATETIME_COLS = {("linked_trend", "created_date"), ("scan_share", "date_created")}


def _period(table: str, col: str, p: Params, alias: str = "") -> str:
    ref = f"{alias}.{col}" if alias else col
    expr = f"DATE({ref})" if (table, col) in _DATETIME_COLS else ref
    return f"{expr} >= DATE '{p.start.isoformat()}' AND {expr} < DATE '{p.end.isoformat()}'"


def _where(table: str, date_col: str | None, state_col: str | None, p: Params, alias: str = "",
           extra: str = "") -> str:
    parts = []
    if date_col:
        parts.append(_period(table, date_col, p, alias))
    if state_col and p.state_code is not None:
        parts.append(f"{alias + '.' if alias else ''}{state_col} = {int(p.state_code)}")
    if extra:
        parts.append(extra)
    return ("WHERE " + " AND ".join(parts)) if parts else ""


def _bucket(table: str, col: str, grain: str, alias: str = "") -> tuple[str, str]:
    ref = f"{alias}.{col}" if alias else col
    d = f"DATE({ref})" if (table, col) in _DATETIME_COLS else ref
    if grain == "day":
        return d, f"FORMAT_DATE('%d %b %Y', {d})"
    if grain == "week":
        b = f"DATE_TRUNC({d}, WEEK(MONDAY))"
        return b, f"FORMAT_DATE('Week of %d %b %Y', {b})"
    b = f"DATE_TRUNC({d}, MONTH)"
    return b, f"FORMAT_DATE('%b %Y', {b})"


def _state_map() -> str:
    return f"(SELECT DISTINCT state_code, state_name FROM {_t('state_district_master')})"


_OWNERSHIP = ("CASE {c} WHEN 'G' THEN 'Government' WHEN 'P' THEN 'Private' "
              "WHEN 'PP' THEN 'Public-Private Partnership' ELSE COALESCE({c}, 'Not recorded') END")


# --------------------------------------------------------------------------- metric builders
def _value(key: str, measure_sql: str, date_col: str | None, state_col: str | None,
           extra: str = "") -> Callable[[Params], str]:
    return lambda p: f"SELECT {measure_sql} AS value FROM {_t(key)} {_where(key, date_col, state_col, p, extra=extra)}"


def _trend(key: str, measure_sql: str, date_col: str, state_col: str | None) -> Callable[[Params], str]:
    def sql(p: Params) -> str:
        b, label = _bucket(key, date_col, p.grain)
        return (f"SELECT {label} AS period, {measure_sql} AS value FROM {_t(key)} "
                f"{_where(key, date_col, state_col, p)} GROUP BY period ORDER BY MIN({b})")
    return sql


def _state_label(state_col: str, fallback: str | None = None) -> str:
    """The state's name from the map; rows whose code is not in the map are kept
    (so a breakdown always adds up to the total), labelled by code."""
    alt = fallback or f"CONCAT('State code ', CAST(t.{state_col} AS STRING))"
    return f"CASE WHEN t.{state_col} IS NULL THEN 'Not recorded' ELSE COALESCE(n.state_name, {alt}) END"


def _by_state(key: str, measure_sql: str, date_col: str | None, state_col: str,
              extra: str = "", fallback: str | None = None) -> Callable[[Params], str]:
    return lambda p: (
        f"SELECT {_state_label(state_col, fallback)} AS state, {measure_sql} AS value FROM {_t(key)} t "
        f"LEFT JOIN {_state_map()} n ON t.{state_col} = n.state_code "
        f"{_where(key, date_col, state_col, p, alias='t', extra=extra)} "
        f"GROUP BY state ORDER BY value DESC")


def _by_label(key: str, label_sql: str, label: str, measure_sql: str, date_col: str | None,
              state_col: str | None, extra: str = "", limit: int | None = None) -> Callable[[Params], str]:
    return lambda p: (
        f"SELECT {label_sql} AS {label}, {measure_sql} AS value FROM {_t(key)} "
        f"{_where(key, date_col, state_col, p, extra=extra)} GROUP BY {label} ORDER BY value DESC"
        + (f" LIMIT {limit}" if limit else ""))


_DOC_TYPES = [("healthdocumentrecord", "Health document records"), ("diagnosticreport", "Diagnostic reports"),
              ("prescription", "Prescriptions"), ("invoice", "Invoices"),
              ("dischargesummary", "Discharge summaries"), ("opconsultation", "OP consultations"),
              ("immunizationrecord", "Immunisation records"), ("wellnessrecord", "Wellness records")]


def _doc_types_sql(p: Params) -> str:
    sums = ", ".join(f"SUM({c}_count) AS {c}" for c, _ in _DOC_TYPES)
    return f"SELECT {sums} FROM {_t('linked_trend')} {_where('linked_trend', 'created_date', 'state_code', p)}"


def _doc_types_post(rows: list[dict]) -> list[dict]:
    r = rows[0] if rows else {}
    out = [{"document_type": label, "value": r.get(c) or 0} for c, label in _DOC_TYPES]
    return sorted(out, key=lambda x: -float(x["value"] or 0))


_PAY_STATUS = ("CASE UPPER(payment_status) WHEN 'NA' THEN 'Not available' "
               "ELSE INITCAP(COALESCE(payment_status, 'Not recorded')) END")

C_ABHA, C_FAC, C_HPR, C_LINK, C_BL, C_SS, C_SP, C_BR = (
    "ABHA", "Facilities", "Health professionals", "Record linking", "Facility–bridge links",
    "Scan & Share", "Scan & Pay", "Bridges")

_ABHA = "SUM(overall_count)"
_ABHA_T = "SUM(t.overall_count)"
_FAC = "COUNT(DISTINCT hfr_id)"
_HPR = "SUM(registered_count)"
_LINK = "SUM(record_linked_count)"
_SS = "SUM(counts)"
_SP = "SUM(facility_count)"

METRICS: list[Metric] = [
    # ---- ABHA ----
    Metric("abha_created", C_ABHA, "ABHA IDs created",
           "Number of ABHA (Ayushman Bharat Health Account) IDs created in the period.",
           "value", "count", ("tile",), "top_indicators", "created_date", "state_code", measure="ABHA IDs created",
           sql=_value("top_indicators", _ABHA, "created_date", "state_code")),
    Metric("abha_trend", C_ABHA, "ABHA creation trend",
           "ABHA IDs created in each day, week or month of the period.",
           "trend", "count", ("line", "bar", "area", "table"), "top_indicators", "created_date", "state_code",
           measure="ABHA IDs created", sql=_trend("top_indicators", _ABHA, "created_date", "state_code")),
    Metric("abha_by_state", C_ABHA, "ABHA IDs by state",
           "ABHA IDs created in the period, by state.",
           "ranking", "count", ("bar", "pie", "table"), "top_indicators", "created_date", "state_code",
           measure="ABHA IDs created", sql=_by_state("top_indicators", _ABHA_T, "created_date", "state_code")),
    Metric("abha_by_district", C_ABHA, "ABHA IDs by district",
           "ABHA IDs created in the period, by district of the selected state (choose a state for this metric).",
           "ranking", "count", ("bar", "table"), "top_indicators", "created_date", "state_code", min_role="analyst",
           measure="ABHA IDs created",
           sql=lambda p: (
               f"SELECT CASE WHEN t.district_code IS NULL THEN 'Not recorded' ELSE COALESCE(m.district_name, "
               f"CONCAT('District code ', CAST(t.district_code AS STRING))) END AS district, {_ABHA_T} AS value "
               f"FROM {_t('top_indicators')} t "
               f"LEFT JOIN {_t('state_district_master')} m ON t.district_code = m.district_code "
               f"{_where('top_indicators', 'created_date', 'state_code', p, alias='t')} "
               f"GROUP BY district ORDER BY value DESC")),
    # ---- Facilities ----
    Metric("facilities_verified", C_FAC, "Facilities verified",
           "Distinct health facilities verified in the facility registry (HFR) in the period, counted by HFR ID.",
           "value", "count", ("tile",), "facility_registry", "verified_date", "state_code", measure="Facilities verified",
           sql=_value("facility_registry", _FAC, "verified_date", "state_code")),
    Metric("facilities_trend", C_FAC, "Facility verification trend",
           "Distinct facilities verified in each day, week or month of the period.",
           "trend", "count", ("line", "bar", "table"), "facility_registry", "verified_date", "state_code",
           measure="Facilities verified", sql=_trend("facility_registry", _FAC, "verified_date", "state_code")),
    Metric("facilities_by_ownership", C_FAC, "Facilities by ownership",
           "Facilities verified in the period, by ownership: Government, Private or Public-Private Partnership.",
           "mix", "count", ("pie", "bar", "table"), "facility_registry", "verified_date", "state_code",
           measure="Facilities verified",
           sql=_by_label("facility_registry", _OWNERSHIP.format(c="facility_ownership"), "ownership", _FAC,
                         "verified_date", "state_code")),
    Metric("facilities_by_type", C_FAC, "Facilities by type",
           "Facilities verified in the period, by facility type (top 10 types).",
           "ranking", "count", ("bar", "table"), "facility_registry", "verified_date", "state_code",
           measure="Facilities verified", top_n=10,
           sql=_by_label("facility_registry", "facility_type_name", "facility_type", _FAC, "verified_date",
                         "state_code", extra="facility_type_name IS NOT NULL", limit=10)),
    Metric("facilities_by_state", C_FAC, "Facilities by state",
           "Distinct facilities verified in the period, by state.",
           "ranking", "count", ("bar", "table"), "facility_registry", "verified_date", "state_code",
           measure="Facilities verified",
           sql=_by_state("facility_registry", "COUNT(DISTINCT t.hfr_id)", "verified_date", "state_code")),
    # ---- Health professionals ----
    Metric("professionals_registered", C_HPR, "Health professionals registered",
           "Health professionals registered in the professionals registry (HPR) in the period.",
           "value", "count", ("tile",), "professionals_registry", "created_date", "state_code",
           measure="Professionals registered", sql=_value("professionals_registry", _HPR, "created_date", "state_code")),
    Metric("professionals_trend", C_HPR, "Professional registration trend",
           "Health professionals registered in each day, week or month of the period.",
           "trend", "count", ("line", "bar", "table"), "professionals_registry", "created_date", "state_code",
           measure="Professionals registered", sql=_trend("professionals_registry", _HPR, "created_date", "state_code")),
    Metric("professionals_by_type", C_HPR, "Professionals by type",
           "Health professionals registered in the period, by type: Doctor, Nurse or Pharmacist.",
           "mix", "count", ("pie", "bar", "table"), "professionals_registry", "created_date", "state_code",
           measure="Professionals registered",
           sql=_by_label("professionals_registry",
                         "CASE hpr_type WHEN 'd' THEN 'Doctor' WHEN 'n' THEN 'Nurse' WHEN 'p' THEN 'Pharmacist' "
                         "ELSE COALESCE(UPPER(hpr_type), 'Not recorded') END", "professional_type", _HPR,
                         "created_date", "state_code")),
    Metric("professionals_by_state", C_HPR, "Professionals by state",
           "Health professionals registered in the period, by state.",
           "ranking", "count", ("bar", "table"), "professionals_registry", "created_date", "state_code",
           measure="Professionals registered",
           sql=_by_state("professionals_registry", "SUM(t.registered_count)", "created_date", "state_code")),
    # ---- Record linking ----
    Metric("records_linked", C_LINK, "Health records linked",
           "Health records linked to ABHA IDs in the period (all document types).",
           "value", "count", ("tile",), "linked_trend", "created_date", "state_code", measure="Records linked",
           sql=_value("linked_trend", _LINK, "created_date", "state_code")),
    Metric("records_trend", C_LINK, "Record linking trend",
           "Health records linked in each day, week or month of the period.",
           "trend", "count", ("line", "bar", "area", "table"), "linked_trend", "created_date", "state_code",
           measure="Records linked", sql=_trend("linked_trend", _LINK, "created_date", "state_code")),
    Metric("records_by_doc_type", C_LINK, "Records by document type",
           "Unique health records linked in the period, by document type (prescriptions, diagnostic reports and so on).",
           "mix", "count", ("bar", "pie", "table"), "linked_trend", "created_date", "state_code",
           measure="Records linked", sql=_doc_types_sql, post=_doc_types_post),
    Metric("records_by_state", C_LINK, "Records linked by state",
           "Health records linked in the period, by state.",
           "ranking", "count", ("bar", "table"), "linked_trend", "created_date", "state_code", measure="Records linked",
           sql=_by_state("linked_trend", "SUM(t.record_linked_count)", "created_date", "state_code")),
    Metric("records_by_bridge", C_LINK, "Top bridges by records linked",
           "Health records linked in the period, by the bridge (health software) that linked them (top 10).",
           "ranking", "count", ("bar", "table"), "linked_trend", "created_date", "state_code", measure="Records linked",
           top_n=10,
           sql=_by_label("linked_trend", "partner_name", "bridge", _LINK, "created_date", "state_code",
                         extra="partner_name IS NOT NULL", limit=10)),
    # ---- Facility–bridge links (current state) ----
    Metric("active_links", C_BL, "Active facility–bridge links",
           "Facility links to ABDM-enabled software (bridges) that are active now. Current state, not period-bound.",
           "value", "count", ("tile",), "linked_facility", None, "state", measure="Active links",
           sql=_value("linked_facility", "COUNTIF(active = 't')", None, "state")),
    Metric("links_by_bridge", C_BL, "Top bridges by active links",
           "Active facility links by bridge (top 10). Current state, not period-bound.",
           "ranking", "count", ("bar", "table"), "linked_facility", None, "state", measure="Active links", top_n=10,
           sql=_by_label("linked_facility", "bridge_name", "bridge", "COUNT(*)", None, "state",
                         extra="active = 't' AND bridge_name IS NOT NULL", limit=10)),
    # ---- Scan & Share ----
    Metric("scan_share_txns", C_SS, "Scan & Share transactions",
           "Scan & Share transactions (patients sharing their profile at a facility by scanning a QR code) in the period.",
           "value", "count", ("tile",), "scan_share", "date_created", "state_code", measure="Transactions",
           sql=_value("scan_share", _SS, "date_created", "state_code")),
    Metric("scan_share_trend", C_SS, "Scan & Share trend",
           "Scan & Share transactions in each day, week or month of the period.",
           "trend", "count", ("line", "bar", "area", "table"), "scan_share", "date_created", "state_code",
           measure="Transactions", sql=_trend("scan_share", _SS, "date_created", "state_code")),
    Metric("scan_share_by_state", C_SS, "Scan & Share by state",
           "Scan & Share transactions in the period, by state.",
           "ranking", "count", ("bar", "pie", "table"), "scan_share", "date_created", "state_code",
           measure="Transactions",
           sql=_by_state("scan_share", "SUM(t.counts)", "date_created", "state_code",
                         fallback="INITCAP(t.state_name)")),
    Metric("scan_share_by_ownership", C_SS, "Scan & Share by facility ownership",
           "Scan & Share transactions in the period, by the facility's ownership.",
           "mix", "count", ("pie", "bar", "table"), "scan_share", "date_created", "state_code", measure="Transactions",
           sql=_by_label("scan_share", "COALESCE(facility_ownership_desc, 'Not recorded')", "ownership", _SS,
                         "date_created", "state_code")),
    Metric("scan_share_top_facilities", C_SS, "Top facilities by Scan & Share",
           "Facilities with the most Scan & Share transactions in the period (top 10).",
           "ranking", "count", ("bar", "table"), "scan_share", "date_created", "state_code", min_role="senior_analyst",
           measure="Transactions", top_n=10,
           sql=_by_label("scan_share", "facility_name", "facility", _SS, "date_created", "state_code",
                         extra="facility_name IS NOT NULL", limit=10)),
    # ---- Scan & Pay ----
    Metric("scan_pay_txns", C_SP, "Scan & Pay transactions",
           "Scan & Pay transactions (patients paying at a facility by scanning a QR code) in the period, all statuses.",
           "value", "count", ("tile",), "scan_pay", "date_created", "state", measure="Transactions",
           sql=_value("scan_pay", _SP, "date_created", "state")),
    Metric("scan_pay_amount", C_SP, "Scan & Pay amount",
           "Total amount of Scan & Pay transactions in the period, in rupees, all payment statuses.",
           "value", "rupees", ("tile",), "scan_pay", "date_created", "state", measure="Amount (₹)",
           sql=_value("scan_pay", "SUM(payment_amount)", "date_created", "state")),
    Metric("scan_pay_success_rate", C_SP, "Scan & Pay success rate",
           "Share of Scan & Pay transactions in the period whose payment status is Success.",
           "value", "percent", ("tile",), "scan_pay", "date_created", "state", measure="Success rate (%)",
           sql=_value("scan_pay", "ROUND(100 * SAFE_DIVIDE(SUM(IF(UPPER(payment_status) = 'SUCCESS', facility_count, 0)), "
                      "SUM(facility_count)), 2)", "date_created", "state")),
    Metric("scan_pay_by_status", C_SP, "Scan & Pay by payment status",
           "Scan & Pay transactions in the period, by payment status as recorded (statuses are shown as stored).",
           "mix", "count", ("bar", "pie", "table"), "scan_pay", "date_created", "state", measure="Transactions",
           sql=_by_label("scan_pay", _PAY_STATUS, "payment_status", _SP, "date_created", "state")),
    Metric("scan_pay_trend", C_SP, "Scan & Pay trend",
           "Scan & Pay transactions in each day, week or month of the period.",
           "trend", "count", ("line", "bar", "table"), "scan_pay", "date_created", "state", measure="Transactions",
           sql=_trend("scan_pay", _SP, "date_created", "state")),
    Metric("scan_pay_by_service", C_SP, "Scan & Pay by service type",
           "Scan & Pay transactions in the period, by the hospital service paid for (top 10).",
           "ranking", "count", ("bar", "table"), "scan_pay", "date_created", "state", measure="Transactions", top_n=10,
           sql=_by_label("scan_pay", "service_type", "service_type", _SP, "date_created", "state",
                         extra="service_type IS NOT NULL", limit=10)),
    # ---- Bridges (current state) ----
    Metric("bridges_by_status", C_BR, "Bridges by status",
           "Registered bridges (health software integrated with ABDM) by status: Active, Deactivated or Consumer. "
           "Current state, not period-bound or state-specific.",
           "mix", "count", ("pie", "bar", "table"), "bridge_integrator", None, None, measure="Bridges",
           sql=_by_label("bridge_integrator",
                         "CASE status WHEN 'ACTIVE' THEN 'Active' WHEN 'DEACTIVATE' THEN 'Deactivated' "
                         "WHEN 'CONSUMER' THEN 'Consumer' ELSE COALESCE(status, 'Not recorded') END",
                         "status", "COUNT(*)", None, None)),
]

BY_ID: dict[str, Metric] = {m.id: m for m in METRICS}
CATEGORIES: list[str] = list(dict.fromkeys(m.category for m in METRICS))

# The fixed weekly / monthly report: same metrics, the period changes (docs/report-builder.md).
FIXED_REPORT: list[tuple[str, str]] = [
    ("abha_created", "tile"), ("abha_trend", "line"), ("abha_by_state", "bar"),
    ("facilities_verified", "tile"), ("facilities_by_ownership", "pie"),
    ("professionals_registered", "tile"), ("professionals_by_type", "pie"),
    ("records_linked", "tile"), ("records_by_doc_type", "bar"),
    ("scan_share_txns", "tile"), ("scan_share_by_state", "bar"),
    ("scan_pay_txns", "tile"), ("scan_pay_amount", "tile"), ("scan_pay_success_rate", "tile"),
    ("scan_pay_by_status", "bar"),
    ("active_links", "tile"), ("links_by_bridge", "bar"),
]
