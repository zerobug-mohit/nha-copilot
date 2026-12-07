"""Central configuration, loaded from environment / .env.

Every external coordinate (GCP project, dataset, table names, credentials,
OpenAI key/model, JWT secret) lives here so nothing is hardcoded elsewhere.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/ directory (this file is backend/app/config.py)
BACKEND_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # BigQuery
    gcp_project: str = "nha-conversational-analytics"
    bq_dataset: str = "nha_conversational_analytics"
    # ABDM digital-adoption tables (no merged table — joined by facility ID /
    # geography, see GOVERNANCE.md §10). Override any of these via the env if the
    # loaded table names differ.
    bq_facility_registry_table: str = "health_facility_registry"
    bq_professionals_registry_table: str = "health_professionals_registry"
    bq_top_indicators_table: str = "healthid_top_indicators"
    bq_linked_trend_table: str = "healthid_linked_trend"
    bq_linked_facility_table: str = "linked_facility"
    bq_scan_share_table: str = "scan_and_share"
    bq_scan_pay_table: str = "scan_pay_count"
    bq_state_district_master_table: str = "state_district_master"
    bq_bridge_integrator_table: str = "integrator_detail"
    # Auth to BigQuery — provide EITHER of these (inline JSON takes precedence):
    #   google_credentials_json : the full service-account key JSON, inline
    #   google_application_credentials : a path to the key file
    google_credentials_json: str = ""
    google_application_credentials: str = ""
    bq_max_bytes_billed: int = 2_147_483_648  # 2 GB
    # Guardrails (app/guardrails.py, docs/guardrails.md)
    bq_max_result_rows: int = 2000       # hard cap on rows any answer query returns
    guard_max_list_rows: int = 100       # raw-row lists (no aggregation) are cut to this
    guard_max_paged_rows: int = 1000     # most rows reachable by paging one answer ("Next 100 rows")
    guard_max_message_chars: int = 1000  # longest message / reply accepted

    # LLM (any OpenAI-compatible endpoint). Leave OPENAI_BASE_URL empty for
    # OpenAI itself; point it at vLLM / LM Studio / Ollama to run an open model,
    # e.g. OPENAI_BASE_URL=http://localhost:1234/v1 with OPENAI_MODEL=gemma-...
    # (most local servers accept any non-empty OPENAI_API_KEY).
    openai_api_key: str = ""
    openai_base_url: str = ""
    openai_model: str = "gpt-4.1"
    # A (typically stronger) model for the Explorer's idea generation. Falls back
    # to openai_model when unset. e.g. "gpt-4.1" or a reasoning model.
    openai_explorer_model: str = ""
    # How to ask the model for JSON:
    #   auto        — json_object on OpenAI; json_schema (when the call supplies a
    #                 schema) or plain text + extraction on other endpoints
    #   json_object — response_format={"type":"json_object"} (OpenAI, vLLM)
    #   json_schema — structured outputs with the call's schema (LM Studio, vLLM)
    #   none        — plain text; the JSON is extracted from the reply
    llm_json_mode: str = "auto"
    llm_temperature: float = 0.1
    llm_max_tokens: int = 0  # 0 = server default
    llm_timeout_seconds: float = 180.0
    # Sent as `reasoning_effort` when set (e.g. "none" turns Gemma 4's thinking
    # off on LM Studio: ~3x faster). Empty = not sent (OpenAI GPT-4.1 rejects it).
    llm_reasoning_effort: str = ""
    # Some open-model chat templates (e.g. Gemma 3) have no system role:
    # set true to send the system prompt as the first part of the user turn.
    # (Detected automatically when the server rejects the system role.)
    llm_merge_system_prompt: bool = False
    # Extra JSON merged into every request body, for server-specific options,
    # e.g. vLLM: {"chat_template_kwargs": {"enable_thinking": false}}
    llm_extra_body: str = ""
    # Steps that may use the model's own thinking mode ("reasoning" models such as
    # Gemma 4 with thinking on, Qwen3, DeepSeek-R1). Every step also reasons in a
    # JSON field, so this is a bonus where the server supports it. Comma list of:
    # reason, rescue, understand, plan, sql — or "" to turn it off.
    llm_thinking_steps: str = "reason,rescue"
    # Request fields that switch thinking on for those steps (merged into the body).
    # vLLM / SGLang + Gemma 4 or Qwen3: {"chat_template_kwargs": {"enable_thinking": true}}
    llm_thinking_body: str = '{"chat_template_kwargs": {"enable_thinking": true}}'

    # LangGraph chat pipeline (POST /chat/stream)
    # clarify_confirm — when to show the "did I understand correctly?" step:
    #   always (default) | when_clarified (only after clarifying questions) | never
    clarify_confirm: str = "always"
    clarify_max_rounds: int = 2  # rounds of clarifying questions before confirming
    # Reasoning step: list the readings of the question; ask when they give different numbers.
    clarify_reasoning: bool = True
    # While the confirm card waits for the user, run plan → write_sql → check_sql
    # in the background on exactly the state the card shows; after "yes" the
    # graph reuses those steps only if its state is identical (graph/speculate.py).
    precompute_on_confirm: bool = True
    # Reuse model replies when a step's exact prompt was already answered in a turn
    # that ended with an answer (nl_to_sql/llm_cache.py). Keyed by everything the
    # model sees + model settings + data-profile build; SQL always runs live.
    llm_cache: bool = True
    llm_cache_path: str = "llm_cache.sqlite"
    llm_cache_ttl_hours: float = 168.0
    # Questions that may be asked AFTER confirmation, when doubt appears while
    # planning or when every query attempt failed (the tool asks instead of giving up).
    clarify_late_max_rounds: int = 2
    sql_max_attempts: int = 4  # SQL write -> check/run -> repair attempts
    # SQLite file holding paused/finished conversation state (relative to backend/).
    graph_checkpoint_db: str = "graph_state.sqlite"
    # Data profile (real values/date ranges read from BigQuery; see app/semantic/profile.py)
    data_profile_path: str = "data_profile.json"
    data_profile_max_age_hours: float = 24.0

    # Auth
    jwt_secret: str = "change-me-to-a-long-random-string"
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 480
    # Production users, set via env to override the dev seed accounts. Format:
    #   APP_USERS="user1:password1:role1;user2:password2:role2"
    # Roles: viewer | analyst | senior_analyst | admin. Empty = dev seed users.
    app_users: str = ""

    # App
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    # Folder holding lgd_master.xlsx (geography). Bundled in backend/reference
    # so a fresh clone is self-contained. Resolved relative to backend/.
    reference_data_dir: str = "reference"

    # ----- derived helpers -----
    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def reference_dir(self) -> Path:
        p = Path(self.reference_data_dir)
        if not p.is_absolute():
            p = (BACKEND_DIR / p).resolve()
        return p

    def _resolve(self, raw: str) -> Path:
        p = Path(raw)
        return p if p.is_absolute() else (BACKEND_DIR / p).resolve()

    # Maps the GOVERNANCE.md placeholder keys to the configured table names. The keys
    # here match the {..._TABLE} placeholders substituted in prompt_builder.
    @property
    def table_map(self) -> dict[str, str]:
        return {
            "facility_registry": self.bq_facility_registry_table,
            "professionals_registry": self.bq_professionals_registry_table,
            "top_indicators": self.bq_top_indicators_table,
            "linked_trend": self.bq_linked_trend_table,
            "linked_facility": self.bq_linked_facility_table,
            "scan_share": self.bq_scan_share_table,
            "scan_pay": self.bq_scan_pay_table,
            "state_district_master": self.bq_state_district_master_table,
            "bridge_integrator": self.bq_bridge_integrator_table,
        }

    def table_ref(self, which: str) -> str:
        """Fully qualified, backtick-quoted BigQuery table reference for a
        table_map key (e.g. 'facility_registry')."""
        table = self.table_map.get(which, self.bq_facility_registry_table)
        return f"`{self.gcp_project}.{self.bq_dataset}.{table}`"


@lru_cache
def get_settings() -> Settings:
    return Settings()
