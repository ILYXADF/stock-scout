from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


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
    database_url: str = "postgresql+psycopg://postgres:postgres@localhost:5432/stock_scout"
    redis_url: str = "redis://localhost:6379/0"

    market_data_provider: Literal["finnhub", "mock"] = "mock"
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
