from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from app.domain.evaluator import (
    PricePoint,
    RuleSnapshot,
    RuleStatus,
    RuleType,
    evaluate_rule,
)


def make_rule(
    *,
    rule_type: RuleType = RuleType.PRICE_ABOVE,
    threshold_value: str = "150.00",
    window_minutes: int | None = None,
    cooldown_minutes: int = 60,
    status: RuleStatus = RuleStatus.ARMED,
    last_triggered_at: datetime | None = None,
    cooldown_until: datetime | None = None,
) -> RuleSnapshot:
    return RuleSnapshot(
        id=uuid4(),
        symbol="AAPL",
        rule_type=rule_type,
        threshold_value=Decimal(threshold_value),
        window_minutes=window_minutes,
        cooldown_minutes=cooldown_minutes,
        status=status,
        last_triggered_at=last_triggered_at,
        cooldown_until=cooldown_until,
    )


class TestPriceThresholdRules:
    def test_price_above_boundaries(self) -> None:
        now = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
        rule = make_rule(rule_type=RuleType.PRICE_ABOVE, threshold_value="200.00")

        below = evaluate_rule(rule, Decimal("199.9999"), now)
        assert below.triggered is False
        assert below.next_status == RuleStatus.ARMED

        exact = evaluate_rule(rule, Decimal("200.00"), now)
        assert exact.triggered is True
        assert exact.next_status == RuleStatus.COOLDOWN
        assert exact.last_triggered_at == now
        assert exact.cooldown_until == now + timedelta(minutes=60)
        assert exact.message is not None and "AAPL" in exact.message

        above = evaluate_rule(rule, Decimal("210.50"), now)
        assert above.triggered is True
        assert above.next_status == RuleStatus.COOLDOWN

    def test_price_below_boundaries(self) -> None:
        now = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
        rule = make_rule(rule_type=RuleType.PRICE_BELOW, threshold_value="100.00")

        above = evaluate_rule(rule, Decimal("100.0001"), now)
        assert above.triggered is False
        assert above.next_status == RuleStatus.ARMED

        exact = evaluate_rule(rule, Decimal("100.00"), now)
        assert exact.triggered is True
        assert exact.next_status == RuleStatus.COOLDOWN
        assert exact.cooldown_until == now + timedelta(minutes=60)

        below = evaluate_rule(rule, Decimal("95.25"), now)
        assert below.triggered is True
        assert below.next_status == RuleStatus.COOLDOWN


class TestPercentageChangeRules:
    def test_pct_change_up_uses_oldest_snapshot_in_window(self) -> None:
        now = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
        rule = make_rule(
            rule_type=RuleType.PCT_CHANGE_UP,
            threshold_value="5.0",
            window_minutes=60,
        )
        snapshots = [
            # Outside window (61 minutes old) -> must be ignored even though lower
            PricePoint(price=Decimal("80.00"), fetched_at=now - timedelta(minutes=61)),
            # Exactly on window boundary -> oldest valid baseline
            PricePoint(price=Decimal("100.00"), fetched_at=now - timedelta(minutes=60)),
            # Newer snapshot inside window -> ignored in favor of oldest in window
            PricePoint(price=Decimal("104.00"), fetched_at=now - timedelta(minutes=15)),
        ]

        not_yet = evaluate_rule(rule, Decimal("104.99"), now, snapshots=snapshots)
        assert not_yet.triggered is False
        assert not_yet.baseline_price == Decimal("100.00")
        assert not_yet.pct_change == Decimal("4.9900")

        exact = evaluate_rule(rule, Decimal("105.00"), now, snapshots=snapshots)
        assert exact.triggered is True
        assert exact.next_status == RuleStatus.COOLDOWN
        assert exact.baseline_price == Decimal("100.00")
        assert exact.pct_change == Decimal("5.0000")
        assert exact.message is not None and "+5.00%" in exact.message

    def test_pct_change_down_triggers_at_negative_threshold(self) -> None:
        now = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
        rule = make_rule(
            rule_type=RuleType.PCT_CHANGE_DOWN,
            threshold_value="5.0",
            window_minutes=30,
        )
        snapshots = [
            PricePoint(price=Decimal("200.00"), fetched_at=now - timedelta(minutes=25)),
            PricePoint(price=Decimal("195.00"), fetched_at=now - timedelta(minutes=10)),
        ]

        no_trigger = evaluate_rule(rule, Decimal("190.01"), now, snapshots=snapshots)
        assert no_trigger.triggered is False
        assert no_trigger.pct_change == Decimal("-4.9950")

        exact = evaluate_rule(rule, Decimal("190.00"), now, snapshots=snapshots)
        assert exact.triggered is True
        assert exact.next_status == RuleStatus.COOLDOWN
        assert exact.baseline_price == Decimal("200.00")
        assert exact.pct_change == Decimal("-5.0000")

        deeper_drop = evaluate_rule(rule, Decimal("180.00"), now, snapshots=snapshots)
        assert deeper_drop.triggered is True
        assert deeper_drop.pct_change == Decimal("-10.0000")

    def test_pct_change_without_snapshots_in_window_does_not_trigger(self) -> None:
        now = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
        rule = make_rule(
            rule_type=RuleType.PCT_CHANGE_UP,
            threshold_value="3.0",
            window_minutes=15,
        )
        old_only = [PricePoint(price=Decimal("100.00"), fetched_at=now - timedelta(minutes=20))]

        result = evaluate_rule(rule, Decimal("120.00"), now, snapshots=old_only)
        assert result.triggered is False
        assert result.reason == "missing_or_invalid_baseline"


class TestCooldownAndPausedStateMachine:
    def test_cooldown_suppresses_alerts_before_expiration(self) -> None:
        triggered_at = datetime(2026, 12, 22, 11, 0, tzinfo=UTC)
        cooldown_until = triggered_at + timedelta(minutes=60)
        rule = make_rule(
            rule_type=RuleType.PRICE_ABOVE,
            threshold_value="150.00",
            status=RuleStatus.COOLDOWN,
            last_triggered_at=triggered_at,
            cooldown_until=cooldown_until,
        )

        result = evaluate_rule(
            rule,
            Decimal("250.00"),
            cooldown_until - timedelta(seconds=1),
        )
        assert result.triggered is False
        assert result.next_status == RuleStatus.COOLDOWN
        assert result.status_changed is False
        assert result.reason == "in_cooldown"

    def test_cooldown_expiration_rearms_and_triggers_when_condition_met(self) -> None:
        triggered_at = datetime(2026, 12, 22, 11, 0, tzinfo=UTC)
        cooldown_until = triggered_at + timedelta(minutes=60)
        rule = make_rule(
            rule_type=RuleType.PRICE_ABOVE,
            threshold_value="150.00",
            cooldown_minutes=30,
            status=RuleStatus.COOLDOWN,
            last_triggered_at=triggered_at,
            cooldown_until=cooldown_until,
        )

        result = evaluate_rule(rule, Decimal("160.00"), cooldown_until)
        assert result.triggered is True
        assert result.next_status == RuleStatus.COOLDOWN
        assert result.status_changed is True
        assert result.last_triggered_at == cooldown_until
        assert result.cooldown_until == cooldown_until + timedelta(minutes=30)

    def test_cooldown_expiration_rearms_to_armed_when_condition_not_met(self) -> None:
        triggered_at = datetime(2026, 12, 22, 11, 0, tzinfo=UTC)
        cooldown_until = triggered_at + timedelta(minutes=60)
        rule = make_rule(
            rule_type=RuleType.PRICE_ABOVE,
            threshold_value="150.00",
            status=RuleStatus.COOLDOWN,
            last_triggered_at=triggered_at,
            cooldown_until=cooldown_until,
        )

        result = evaluate_rule(
            rule,
            Decimal("140.00"),
            cooldown_until + timedelta(minutes=5),
        )
        assert result.triggered is False
        assert result.next_status == RuleStatus.ARMED
        assert result.status_changed is True
        assert result.cooldown_until is None

    def test_paused_rule_never_triggers(self) -> None:
        now = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
        rule = make_rule(
            rule_type=RuleType.PRICE_ABOVE,
            threshold_value="10.00",
            status=RuleStatus.PAUSED,
        )

        result = evaluate_rule(rule, Decimal("500.00"), now)
        assert result.triggered is False
        assert result.next_status == RuleStatus.PAUSED
        assert result.status_changed is False
        assert result.reason == "rule_paused"


class TestInvalidPriceHandling:
    @pytest.mark.parametrize("bad_price", [None, Decimal("0"), Decimal("-15.50")])
    def test_invalid_current_price_is_handled_safely(
        self,
        bad_price: Decimal | None,
    ) -> None:
        now = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
        rule = make_rule(rule_type=RuleType.PRICE_BELOW, threshold_value="200.00")

        result = evaluate_rule(rule, bad_price, now)
        assert result.triggered is False
        assert result.next_status == RuleStatus.ARMED
        assert result.reason == "invalid_current_price"

    @pytest.mark.parametrize("bad_baseline", [Decimal("0"), Decimal("-50.00")])
    def test_invalid_baseline_price_does_not_divide_by_zero(
        self,
        bad_baseline: Decimal,
    ) -> None:
        now = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
        rule = make_rule(
            rule_type=RuleType.PCT_CHANGE_UP,
            threshold_value="5.0",
            window_minutes=60,
        )
        snapshots = [PricePoint(price=bad_baseline, fetched_at=now - timedelta(minutes=10))]

        result = evaluate_rule(rule, Decimal("120.00"), now, snapshots=snapshots)
        assert result.triggered is False
        assert result.reason == "missing_or_invalid_baseline"

    def test_missing_window_minutes_on_pct_rule_is_safe(self) -> None:
        now = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
        rule = make_rule(
            rule_type=RuleType.PCT_CHANGE_UP,
            threshold_value="5.0",
            window_minutes=None,
        )
        result = evaluate_rule(
            rule,
            Decimal("120.00"),
            now,
            snapshots=[PricePoint(price=Decimal("100.00"), fetched_at=now)],
        )
        assert result.triggered is False
        assert result.reason == "missing_window_minutes"
