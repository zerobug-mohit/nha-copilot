"""FastAPI application entry point.

Wires routers, CORS, rate limiting, and startup loading of the semantic layer
and governance prompt.
"""
from __future__ import annotations

import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from app.auth.router import router as auth_router
from app.chat.router import router as chat_router
from app.chat.stream_router import router as chat_stream_router
from app.config import get_settings
from app.query_log.logger import init_db
from app.chat.compare import router as compare_router
from app.chat.paging import router as paging_router
from app.meta.router import router as meta_router
from app.query_log.router import router as query_log_router
from app.rate_limit import limiter
from app.explorer.router import router as explorer_router
from app.report.router import router as report_router
from app.reports.router import router as reports_router

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI(title="NHA Analytics Co-Pilot", version="0.3.0")

settings = get_settings()

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router)
app.include_router(chat_router)
app.include_router(chat_stream_router)
app.include_router(query_log_router)
app.include_router(report_router)
app.include_router(reports_router)
app.include_router(explorer_router)
app.include_router(meta_router)
app.include_router(compare_router)
app.include_router(paging_router)


_DEFAULT_JWT_SECRET = "change-me-to-a-long-random-string"


@app.on_event("startup")
def _startup() -> None:
    # Guardrail G12: with real users configured (production), never sign logins
    # with the public default secret or a short one.
    s = get_settings()
    if s.app_users.strip() and (s.jwt_secret == _DEFAULT_JWT_SECRET or len(s.jwt_secret) < 32):
        raise RuntimeError("JWT_SECRET must be set to a random string of 32+ characters when APP_USERS is set.")
    if s.jwt_secret == _DEFAULT_JWT_SECRET:
        logger.warning("guardrails: JWT_SECRET is the default; fine for local testing only.")
    init_db()
    # Warm the semantic layer so the first query isn't slow / doesn't fail late.
    try:
        from app.semantic.geography import get_geography

        get_geography().load()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Geography preload skipped: %s", exc)
    # Fetch the live BigQuery schema so the LLM gets authoritative column types.
    try:
        from app.db.schema import load_schemas

        loaded = load_schemas()
        logger.info("Loaded live schema for: %s", list(loaded.keys()))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Schema preload skipped: %s", exc)
    # Data profile (real values per column, used to ground questions): loaded from
    # its cache file, or rebuilt from BigQuery (~30 s) in the background if stale.
    import threading

    def _warm_profile() -> None:
        try:
            from app.semantic.profile import get_profile

            n = len(get_profile().get("tables", {}))
            logger.info("Data profile ready for %d tables.", n)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Data profile preload skipped: %s", exc)

    threading.Thread(target=_warm_profile, name="profile-warmup", daemon=True).start()

    # Open the BigQuery connection now (credentials, auth token, first job):
    # cold, the first query of a fresh process took ~12 s; warm, ~0.6 s.
    def _warm_bigquery() -> None:
        try:
            from app.db.bigquery_client import get_bigquery_client

            res = get_bigquery_client().run_select("SELECT 1 AS ok")
            logger.info("BigQuery connection warm%s.", "" if res.ok else f" (failed: {res.error})")
        except Exception as exc:  # noqa: BLE001
            logger.warning("BigQuery warm-up skipped: %s", exc)

    threading.Thread(target=_warm_bigquery, name="bigquery-warmup", daemon=True).start()
    logger.info("NHA Co-pilot backend ready.")


@app.get("/health")
def health():
    return {"status": "ok"}
