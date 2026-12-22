from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from uuid import UUID

PCT_QUANTUM = Decimal("0.0001")
PRICE_QUANTUM = Decimal("0.0001")


class RuleType(StrEnum):
    """Supported stock alert rule types."""

    PRICE_ABOVE = "PRICE_ABOVE"
    PRICE_BELOW = "PRICE_BELOW"
    PCT_CHANGE_UP = "PCT_CHANGE_UP"
    PCT_CHANGE_DOWN = "PCT_CHANGE_DOWN"


class RuleStatus(StrEnum):
    """Lifecycle states for an alert rule."""

    ARMED = "ARMED"
    COOLDOWN = "COOLDOWN"
    PAUSED = "PAUSED"


@dataclass(frozen=True, slots=True)
class PricePoint:
    """Pure value object representing a historical price snapshot."""

    price: Decimal
    fetched_at: datetime


@dataclass(frozen=True, slots=True)
class RuleSnapshot:
    """Framework-independent representation of an alert rule for evaluation."""

    id: UUID
    symbol: str
    rule_type: RuleType
    threshold_value: Decimal
    window_minutes: int | None
    cooldown_minutes: int
    status: RuleStatus
    last_triggered_at: datetime | None = None
    cooldown_until: datetime | None = None


@dataclass(frozen=True, slots=True)
class EvaluationResult:
    """Outcome of evaluating a single alert rule against a price quote."""

    triggered: bool
    next_status: RuleStatus
    status_changed: bool
    cooldown_until: datetime | None = None
    last_triggered_at: datetime | None = None
    baseline_price: Decimal | None = None
    pct_change: Decimal | None = None
    message: str | None = None
    reason: str = ""


def ensure_utc(dt: datetime) -> datetime:
    """Normalize a datetime to timezone-aware UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def select_baseline_price(
    snapshots: Sequence[PricePoint],
    window_minutes: int,
    now: datetime,
) -> Decimal | None:
    """Return the oldest positive price snapshot within [now - window_minutes, now]."""
    if window_minutes <= 0:
        return None

    now_utc = ensure_utc(now)
    window_start = now_utc - timedelta(minutes=window_minutes)

    in_window = [
        snap
        for snap in snapshots
        if window_start <= ensure_utc(snap.fetched_at) <= now_utc
    ]
    if not in_window:
        return None

    oldest = min(in_window, key=lambda snap: ensure_utc(snap.fetched_at))
    if oldest.price <= Decimal("0"):
        return None
    return oldest.price


def evaluate_rule(
    rule: RuleSnapshot,
    current_price: Decimal | None,
    now: datetime,
    snapshots: Sequence[PricePoint] = (),
) -> EvaluationResult:
    """Evaluate an alert rule and compute state transitions purely without I/O.

    State machine:
    1. PAUSED -> skip evaluation.
    2. COOLDOWN -> if now < cooldown_until, skip; if now >= cooldown_until,
       re-arm to ARMED and proceed with condition evaluation.
    3. ARMED -> evaluate threshold condition; when triggered, transition to COOLDOWN.
    """
    now_utc = ensure_utc(now)

    if rule.status == RuleStatus.PAUSED:
        return EvaluationResult(
            triggered=False,
            next_status=RuleStatus.PAUSED,
            status_changed=False,
            cooldown_until=rule.cooldown_until,
            last_triggered_at=rule.last_triggered_at,
            reason="rule_paused",
        )

    effective_status = rule.status
    rearmed = False
    if rule.status == RuleStatus.COOLDOWN:
        cooldown_until_utc = (
            ensure_utc(rule.cooldown_until) if rule.cooldown_until is not None else None
        )
        if cooldown_until_utc is not None and now_utc < cooldown_until_utc:
            return EvaluationResult(
                triggered=False,
                next_status=RuleStatus.COOLDOWN,
                status_changed=False,
                cooldown_until=cooldown_until_utc,
                last_triggered_at=rule.last_triggered_at,
                reason="in_cooldown",
            )
        effective_status = RuleStatus.ARMED
        rearmed = True

    if current_price is None or current_price <= Decimal("0"):
        return EvaluationResult(
            triggered=False,
            next_status=effective_status,
            status_changed=rearmed,
            cooldown_until=None if rearmed else rule.cooldown_until,
            last_triggered_at=rule.last_triggered_at,
            reason="invalid_current_price",
        )

    price = Decimal(current_price)
    threshold = Decimal(rule.threshold_value)
    if threshold <= Decimal("0"):
        return EvaluationResult(
            triggered=False,
            next_status=effective_status,
            status_changed=rearmed,
            cooldown_until=None if rearmed else rule.cooldown_until,
            last_triggered_at=rule.last_triggered_at,
            reason="invalid_threshold",
        )

    triggered = False
    baseline_price: Decimal | None = None
    pct_change_exact: Decimal | None = None
    pct_change_rounded: Decimal | None = None
    message: str | None = None
    reason = "condition_not_met"

    if rule.rule_type == RuleType.PRICE_ABOVE:
        if price >= threshold:
            triggered = True
            reason = "price_above_threshold"
            message = (
                f"{rule.symbol} reached ${price.quantize(PRICE_QUANTUM, rounding=ROUND_HALF_UP)} "
                f"(>= target ${threshold.quantize(PRICE_QUANTUM, rounding=ROUND_HALF_UP)})"
            )

    elif rule.rule_type == RuleType.PRICE_BELOW:
        if price <= threshold:
            triggered = True
            reason = "price_below_threshold"
            formatted_price = price.quantize(PRICE_QUANTUM, rounding=ROUND_HALF_UP)
            formatted_threshold = threshold.quantize(PRICE_QUANTUM, rounding=ROUND_HALF_UP)
            message = (
                f"{rule.symbol} dropped to ${formatted_price} "
                f"(<= target ${formatted_threshold})"
            )

    elif rule.rule_type in (RuleType.PCT_CHANGE_UP, RuleType.PCT_CHANGE_DOWN):
        if rule.window_minutes is None or rule.window_minutes <= 0:
            return EvaluationResult(
                triggered=False,
                next_status=effective_status,
                status_changed=rearmed,
                cooldown_until=None if rearmed else rule.cooldown_until,
                last_triggered_at=rule.last_triggered_at,
                reason="missing_window_minutes",
            )

        baseline_price = select_baseline_price(snapshots, rule.window_minutes, now_utc)
        if baseline_price is None:
            return EvaluationResult(
                triggered=False,
                next_status=effective_status,
                status_changed=rearmed,
                cooldown_until=None if rearmed else rule.cooldown_until,
                last_triggered_at=rule.last_triggered_at,
                reason="missing_or_invalid_baseline",
            )

        pct_change_exact = ((price - baseline_price) / baseline_price) * Decimal("100")
        pct_change_rounded = pct_change_exact.quantize(PCT_QUANTUM, rounding=ROUND_HALF_UP)

        if rule.rule_type == RuleType.PCT_CHANGE_UP and pct_change_exact >= threshold:
            triggered = True
            reason = "pct_change_up_threshold"
            message = (
                f"{rule.symbol} rose {pct_change_rounded:+.2f}% over the last "
                f"{rule.window_minutes}m (from ${baseline_price:.2f} to ${price:.2f}, "
                f"target >= +{threshold:.2f}%)"
            )
        elif rule.rule_type == RuleType.PCT_CHANGE_DOWN and pct_change_exact <= -abs(threshold):
            triggered = True
            reason = "pct_change_down_threshold"
            message = (
                f"{rule.symbol} fell {pct_change_rounded:+.2f}% over the last "
                f"{rule.window_minutes}m (from ${baseline_price:.2f} to ${price:.2f}, "
                f"target <= -{abs(threshold):.2f}%)"
            )

    if triggered:
        new_cooldown_until = now_utc + timedelta(minutes=rule.cooldown_minutes)
        return EvaluationResult(
            triggered=True,
            next_status=RuleStatus.COOLDOWN,
            status_changed=True,
            cooldown_until=new_cooldown_until,
            last_triggered_at=now_utc,
            baseline_price=baseline_price,
            pct_change=pct_change_rounded,
            message=message,
            reason=reason,
        )

    return EvaluationResult(
        triggered=False,
        next_status=effective_status,
        status_changed=rearmed,
        cooldown_until=None if rearmed else rule.cooldown_until,
        last_triggered_at=rule.last_triggered_at,
        baseline_price=baseline_price,
        pct_change=pct_change_rounded,
        reason=reason,
    )
