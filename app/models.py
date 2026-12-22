import uuid
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.domain.evaluator import RuleStatus, RuleType


def utcnow() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(UTC)


class DeliveryStatus(StrEnum):
    """Notification delivery states for triggered alert events."""

    PENDING = "PENDING"
    SENT = "SENT"
    FAILED = "FAILED"


class AlertRule(Base):
    """User-defined stock price alert rule and its cooldown state."""

    __tablename__ = "alert_rules"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    symbol: Mapped[str] = mapped_column(String(16), nullable=False)
    rule_type: Mapped[RuleType] = mapped_column(
        Enum(RuleType, name="rule_type", create_constraint=True),
        nullable=False,
    )
    threshold_value: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    window_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cooldown_minutes: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=60,
        server_default=text("60"),
    )
    status: Mapped[RuleStatus] = mapped_column(
        Enum(RuleStatus, name="rule_status", create_constraint=True),
        nullable=False,
        default=RuleStatus.ARMED,
        server_default=text("'ARMED'"),
    )
    last_triggered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    cooldown_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
    )

    events: Mapped[list["AlertEvent"]] = relationship(
        back_populates="rule",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    __table_args__ = (
        Index("ix_alert_rules_symbol_status", "symbol", "status"),
        Index("ix_alert_rules_status_cooldown_until", "status", "cooldown_until"),
        CheckConstraint("threshold_value > 0", name="threshold_positive"),
        CheckConstraint("cooldown_minutes >= 0", name="cooldown_non_negative"),
        CheckConstraint(
            "window_minutes IS NULL OR window_minutes > 0",
            name="window_positive",
        ),
    )


class PriceSnapshot(Base):
    """Time-series stock price observations used for rolling percentage rules."""

    __tablename__ = "price_snapshots"

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"),
        primary_key=True,
        autoincrement=True,
    )
    symbol: Mapped[str] = mapped_column(String(16), nullable=False)
    price: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        server_default=func.now(),
    )

    __table_args__ = (
        Index("ix_price_snapshots_symbol_fetched_at", "symbol", fetched_at.desc()),
        CheckConstraint("price > 0", name="price_positive"),
    )


class AlertEvent(Base):
    """Triggered alert record and its email delivery state."""

    __tablename__ = "alert_events"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    rule_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("alert_rules.id", ondelete="CASCADE"),
        nullable=False,
    )
    symbol: Mapped[str] = mapped_column(String(16), nullable=False)
    triggered_price: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    baseline_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    pct_change: Mapped[Decimal | None] = mapped_column(Numeric(8, 4), nullable=True)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    delivery_status: Mapped[DeliveryStatus] = mapped_column(
        Enum(DeliveryStatus, name="delivery_status", create_constraint=True),
        nullable=False,
        default=DeliveryStatus.PENDING,
        server_default=text("'PENDING'"),
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    triggered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        server_default=func.now(),
    )
    sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    rule: Mapped["AlertRule"] = relationship(back_populates="events")

    __table_args__ = (
        Index("ix_alert_events_rule_id", "rule_id"),
        Index("ix_alert_events_triggered_at", triggered_at.desc()),
    )
