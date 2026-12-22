import re
from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from app.domain.evaluator import RuleStatus, RuleType
from app.models import DeliveryStatus

SYMBOL_PATTERN = re.compile(r"^[A-Z0-9.\-]{1,16}$")


class AlertRuleCreate(BaseModel):
    """Request payload for creating an alert rule."""

    email: EmailStr
    symbol: str = Field(min_length=1, max_length=16, examples=["AAPL"])
    rule_type: RuleType
    threshold_value: Decimal = Field(gt=Decimal("0"), max_digits=12, decimal_places=4)
    window_minutes: int | None = Field(default=None, ge=1, le=43200)
    cooldown_minutes: int = Field(default=60, ge=0, le=43200)

    @field_validator("symbol")
    @classmethod
    def normalize_and_validate_symbol(cls, value: str) -> str:
        normalized = value.strip().upper()
        if not SYMBOL_PATTERN.fullmatch(normalized):
            raise ValueError(
                "symbol must be 1-16 uppercase alphanumeric characters ('.' and '-' allowed)"
            )
        return normalized

    @model_validator(mode="after")
    def validate_rule_window(self) -> "AlertRuleCreate":
        is_pct = self.rule_type in (RuleType.PCT_CHANGE_UP, RuleType.PCT_CHANGE_DOWN)
        if is_pct and self.window_minutes is None:
            raise ValueError("window_minutes is required for PCT_CHANGE_UP and PCT_CHANGE_DOWN")
        if not is_pct and self.window_minutes is not None:
            raise ValueError("window_minutes is only applicable to percentage change rules")
        return self


class AlertRuleUpdate(BaseModel):
    """Request payload for updating threshold, cooldown, or pause/resume status."""

    threshold_value: Decimal | None = Field(
        default=None,
        gt=Decimal("0"),
        max_digits=12,
        decimal_places=4,
    )
    window_minutes: int | None = Field(default=None, ge=1, le=43200)
    cooldown_minutes: int | None = Field(default=None, ge=0, le=43200)
    status: Literal[RuleStatus.ARMED, RuleStatus.PAUSED] | None = None


class AlertRuleRead(BaseModel):
    """Serialized alert rule representation."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: EmailStr
    symbol: str
    rule_type: RuleType
    threshold_value: Decimal
    window_minutes: int | None
    cooldown_minutes: int
    status: RuleStatus
    last_triggered_at: datetime | None
    cooldown_until: datetime | None
    created_at: datetime
    updated_at: datetime


class AlertEventRead(BaseModel):
    """Serialized alert event history entry."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    rule_id: UUID
    symbol: str
    triggered_price: Decimal
    baseline_price: Decimal | None
    pct_change: Decimal | None
    message: str
    delivery_status: DeliveryStatus
    error_message: str | None
    triggered_at: datetime
    sent_at: datetime | None


class PaginatedAlertEvents(BaseModel):
    """Paginated alert event history response."""

    items: list[AlertEventRead]
    total: int
    limit: int
    offset: int


class EvaluateNowRequest(BaseModel):
    """Optional overrides for manual evaluation cycles in development/demos."""

    price_overrides: dict[str, Decimal] | None = None

    @field_validator("price_overrides")
    @classmethod
    def validate_price_overrides(
        cls,
        value: dict[str, Decimal] | None,
    ) -> dict[str, Decimal] | None:
        if value is None:
            return None
        normalized: dict[str, Decimal] = {}
        for symbol, price in value.items():
            clean_symbol = symbol.strip().upper()
            if not SYMBOL_PATTERN.fullmatch(clean_symbol):
                raise ValueError(
                    f"Invalid ticker symbol {symbol!r}; must match 1-16 uppercase chars"
                )
            if price <= Decimal("0"):
                raise ValueError(f"Override price for {clean_symbol} must be positive")
            normalized[clean_symbol] = price
        return normalized


class EvaluateNowResponse(BaseModel):
    """Summary returned from manual evaluation endpoint."""

    symbols_checked: int
    skipped_symbols: int
    rules_evaluated: int
    alerts_triggered: int
    event_ids: list[UUID]


class HealthResponse(BaseModel):
    """Health check status for database and Redis connectivity."""

    status: Literal["ok", "degraded"]
    database: str
    redis: str
