"""Application configuration and named constants."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"

# Load .env from repo root if present (never commit .env).
load_dotenv(REPO_ROOT / ".env", override=False)

# --- ETA assumption (single named constant) ---
# Average urban two-wheeler delivery speed in km/h, accounting for metro city
# traffic, signals, and short-route stops.
AVG_DELIVERY_SPEED_KMH: float = 24.0
MIN_TRAVEL_MINUTES: int = 5

# --- Order & safety constants ---
SECOND_CONFIRMATION_THRESHOLD_INR: int = 2000
CONFIRMATION_TTL_MINUTES: int = 5
DEFAULT_USER_BUDGET_INR: int = 500

# Demo order lifecycle thresholds (seconds since placed_at)
ORDER_ACCEPTED_SECONDS: int = 20
ORDER_PREPARING_SECONDS: int = 60
ORDER_OUT_FOR_DELIVERY_SECONDS: int = 120
ORDER_DELIVERED_SECONDS: int = 180


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def normalize_database_url(raw_url: str | None) -> str:
    """Normalize Postgres URLs for SQLAlchemy + psycopg3; fallback to SQLite."""
    if not raw_url or not raw_url.strip():
        return f"sqlite:///{(REPO_ROOT / 'twiggy_genie.db').as_posix()}"
    url = raw_url.strip()
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://") :]
    return url


@dataclass(frozen=True)
class Settings:
    database_url: str
    enforce_open_hours: bool
    data_dir: Path
    mcp_issuer_url: str
    mcp_resource_url: str
    mcp_allowed_hosts: list[str]
    mcp_allowed_origins: list[str]
    mcp_allow_all_hosts: bool
    llm_provider: str
    gemini_api_key: str
    gemini_model: str
    groq_api_key: str
    groq_model: str


def _parse_csv(value: str | None, default: list[str]) -> list[str]:
    if not value or not value.strip():
        return default
    return [item.strip() for item in value.split(",") if item.strip()]


def get_settings() -> Settings:
    return Settings(
        database_url=normalize_database_url(os.getenv("DATABASE_URL")),
        enforce_open_hours=_parse_bool(os.getenv("ENFORCE_OPEN_HOURS"), default=False),
        data_dir=DATA_DIR,
        mcp_issuer_url=os.getenv("MCP_ISSUER_URL", "http://127.0.0.1:8000").strip(),
        mcp_resource_url=os.getenv("MCP_RESOURCE_URL", "http://127.0.0.1:8000/mcp").strip(),
        mcp_allowed_hosts=_parse_csv(
            os.getenv("MCP_ALLOWED_HOSTS"),
            ["127.0.0.1:*", "localhost:*", "[::1]:*", "testserver"],
        ),
        mcp_allowed_origins=_parse_csv(
            os.getenv("MCP_ALLOWED_ORIGINS"),
            ["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"],
        ),
        mcp_allow_all_hosts=_parse_bool(os.getenv("MCP_ALLOW_ALL_HOSTS"), default=False),
        llm_provider=os.getenv("LLM_PROVIDER", "gemini").strip().lower(),
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-3-flash-preview").strip(),
        groq_api_key=os.getenv("GROQ_API_KEY", "").strip(),
        groq_model=os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile").strip(),
    )
