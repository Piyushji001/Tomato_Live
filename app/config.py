"""Application settings, read once from environment variables.

Every tunable number in the system lives here so it can be changed per
deployment (and shortened in tests) without touching code.
"""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def _str(name: str, default: str = "") -> str:
    value = os.getenv(name)
    return value if value not in (None, "") else default


def _bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    value = os.getenv(name)
    return int(value) if value not in (None, "") else default


def _float(name: str, default: float) -> float:
    value = os.getenv(name)
    return float(value) if value not in (None, "") else default


def _timezone(name: str, default: str) -> str:
    value = _str(name, default)
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"{name}={value!r} is not a valid IANA timezone (e.g. Asia/Kolkata)") from exc
    return value


def _normalise_db_url(url: str) -> str:
    # Some platforms hand out SQLAlchemy-style URLs; asyncpg wants plain postgres://
    for prefix in ("postgresql+asyncpg://", "postgres+asyncpg://"):
        if url.startswith(prefix):
            return "postgresql://" + url[len(prefix) :]
    return url


@dataclass(frozen=True)
class Settings:
    env: str
    port: int
    log_level: str

    database_url: str
    db_pool_min: int
    db_pool_max: int
    redis_url: str

    jwt_secret: str
    jwt_ttl_seconds: int
    admin_email: str
    admin_password: str

    eval_enabled: bool
    seed_demo_accounts: bool

    payment_webhook_secret: str
    webhook_tolerance_seconds: int
    payment_strict_amount: bool

    # Dispatch
    run_worker: bool
    offer_timeout_seconds: float
    dispatch_radius_km: float
    dispatch_max_radius_km: float
    dispatch_retry_max_seconds: float
    default_rider_capacity: int
    rider_offline_after_seconds: int
    batching_enabled: bool
    batch_max_pickup_gap_km: float
    batch_max_detour_km: float
    batch_bonus_km: float
    surge_enabled: bool
    surge_threshold: float

    # ETA model
    rider_speed_kmph: float
    road_factor: float
    default_prep_minutes: float

    # Rate limiting
    rate_limit_enabled: bool
    rate_limit_per_minute: int
    location_rate_limit_per_minute: int
    auth_rate_limit_per_minute: int

    # Observability
    metrics_token: str
    display_timezone: str  # wall-clock times in human-facing text (AI support answers)

    # AI support
    llm_provider: str  # auto | anthropic | openai | none
    anthropic_api_key: str
    openai_api_key: str
    openai_base_url: str
    llm_model: str
    llm_timeout_seconds: float


DEV_JWT_SECRET = "dev-only-change-me-please-32-bytes-min"


def _jwt_secret(env: str) -> str:
    """Never fall back to a publicly known secret outside development/test.

    If JWT_SECRET is missing in production we generate a random one, so tokens
    cannot be forged (they just stop working after a restart). Set JWT_SECRET!
    """
    configured = _str("JWT_SECRET", "")
    if configured:
        return configured
    return DEV_JWT_SECRET if env in ("development", "test") else secrets.token_urlsafe(48)


def load_settings() -> Settings:
    env = _str("APP_ENV", "development")
    return Settings(
        env=env,
        port=_int("PORT", 8000),
        log_level=_str("LOG_LEVEL", "INFO"),
        database_url=_normalise_db_url(_str("DATABASE_URL", "postgresql://postgres@127.0.0.1:5432/tomato")),
        db_pool_min=_int("DB_POOL_MIN", 2),
        db_pool_max=_int("DB_POOL_MAX", 20),
        redis_url=_str("REDIS_URL", "redis://127.0.0.1:6379/0"),
        jwt_secret=_jwt_secret(env),
        jwt_ttl_seconds=_int("JWT_TTL_SECONDS", 7 * 24 * 3600),
        admin_email=_str("ADMIN_EMAIL", ""),
        admin_password=_str("ADMIN_PASSWORD", ""),
        eval_enabled=_bool("EVAL_ENABLED", False),
        seed_demo_accounts=_bool("SEED_DEMO_ACCOUNTS", False),
        payment_webhook_secret=_str("PAYMENT_WEBHOOK_SECRET", "whsec_aiopen_r2_test"),
        webhook_tolerance_seconds=_int("WEBHOOK_TOLERANCE_SECONDS", 300),
        payment_strict_amount=_bool("PAYMENT_STRICT_AMOUNT", True),
        run_worker=_bool("RUN_WORKER", True),
        offer_timeout_seconds=_float("OFFER_TIMEOUT_SECONDS", 30.0),
        dispatch_radius_km=_float("DISPATCH_RADIUS_KM", 5.0),
        dispatch_max_radius_km=_float("DISPATCH_MAX_RADIUS_KM", 8.0),
        dispatch_retry_max_seconds=_float("DISPATCH_RETRY_MAX_SECONDS", 3.0),
        default_rider_capacity=_int("DEFAULT_RIDER_CAPACITY", 2),
        rider_offline_after_seconds=_int("RIDER_OFFLINE_AFTER_SECONDS", 60),
        batching_enabled=_bool("BATCHING_ENABLED", True),
        batch_max_pickup_gap_km=_float("BATCH_MAX_PICKUP_GAP_KM", 0.5),
        batch_max_detour_km=_float("BATCH_MAX_DETOUR_KM", 2.0),
        batch_bonus_km=_float("BATCH_BONUS_KM", 1.5),
        surge_enabled=_bool("SURGE_ENABLED", True),
        surge_threshold=_float("SURGE_THRESHOLD", 1.5),
        rider_speed_kmph=_float("RIDER_SPEED_KMPH", 20.0),
        road_factor=_float("ROAD_FACTOR", 1.3),
        default_prep_minutes=_float("DEFAULT_PREP_MINUTES", 15.0),
        rate_limit_enabled=_bool("RATE_LIMIT_ENABLED", True),
        rate_limit_per_minute=_int("RATE_LIMIT_PER_MINUTE", 6000),
        location_rate_limit_per_minute=_int("LOCATION_RATE_LIMIT_PER_MINUTE", 1200),
        auth_rate_limit_per_minute=_int("AUTH_RATE_LIMIT_PER_MINUTE", 600),
        metrics_token=_str("METRICS_TOKEN", ""),
        display_timezone=_timezone("DISPLAY_TIMEZONE", "Asia/Kolkata"),
        llm_provider=_str("LLM_PROVIDER", "auto").lower(),
        anthropic_api_key=_str("ANTHROPIC_API_KEY", ""),
        openai_api_key=_str("OPENAI_API_KEY", ""),
        openai_base_url=_str("OPENAI_BASE_URL", "https://api.openai.com/v1"),
        llm_model=_str("LLM_MODEL", ""),
        llm_timeout_seconds=_float("LLM_TIMEOUT_SECONDS", 12.0),
    )


settings = load_settings()
