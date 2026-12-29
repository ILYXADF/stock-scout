import os
from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _default_database_url() -> str:
    if os.environ.get("VERCEL") == "1" and not os.environ.get("DATABASE_URL"):
        return "sqlite:////tmp/stock_scout.db"
    return "postgresql+psycopg://postgres:postgres@localhost:5432/stock_scout"


def _default_market_data_provider() -> Literal["finnhub", "yahoo", "mock"]:
    if os.environ.get("VERCEL") == "1" and not os.environ.get("MARKET_DATA_PROVIDER"):
        return "yahoo"
    return "mock"


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "Stock Scout & Alerting Service"
    app_version: str = "0.1.0"
    database_url: str = Field(default_factory=_default_database_url)
    redis_url: str = "redis://localhost:6379/0"

    market_data_provider: Literal["finnhub", "yahoo", "mock"] = Field(
        default_factory=_default_market_data_provider
    )
    finnhub_api_key: str = ""

    notifier_provider: Literal["resend", "console"] = "console"
    resend_api_key: str = ""
    email_from: str = "alerts@yourdomain.com"

    poll_interval_seconds: int = Field(default=60, ge=1)
    price_cache_ttl_seconds: int = Field(default=30, ge=0)
    http_timeout_seconds: float = Field(default=10.0, gt=0)
    http_max_retries: int = Field(default=3, ge=0)


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
