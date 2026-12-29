from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from html import escape
from uuid import UUID

from redis import Redis
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session, joinedload, sessionmaker

from app.config import get_settings
from app.db import SessionLocal
from app.domain.evaluator import (
    PricePoint,
    RuleSnapshot,
    RuleStatus,
    RuleType,
    ensure_utc,
    evaluate_rule,
)
from app.models import AlertEvent, AlertRule, DeliveryStatus, PriceSnapshot
from app.services.market_data import (
    CachedMarketDataService,
    build_market_data_provider,
)
from app.services.notifier import (
    Notifier,
    PermanentNotificationError,
    TransientNotificationError,
    build_notifier,
)
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


def _to_rule_snapshot(rule: AlertRule) -> RuleSnapshot:
    return RuleSnapshot(
        id=rule.id,
        symbol=rule.symbol,
        rule_type=rule.rule_type,
        threshold_value=rule.threshold_value,
        window_minutes=rule.window_minutes,
        cooldown_minutes=rule.cooldown_minutes,
        status=rule.status,
        last_triggered_at=rule.last_triggered_at,
        cooldown_until=rule.cooldown_until,
    )


def _is_vercel_serverless_without_redis() -> bool:
    import os

    return os.environ.get("VERCEL") == "1" and not os.environ.get("REDIS_URL")


def _enqueue_email_default(event_id: str) -> None:
    if _is_vercel_serverless_without_redis():
        deliver_alert_email(event_id)
        return
    send_alert_email.delay(event_id)


def run_evaluation_cycle(
    *,
    session_factory: sessionmaker[Session] = SessionLocal,
    market_data_service: CachedMarketDataService | None = None,
    enqueue_email_fn: Callable[[str], None] = _enqueue_email_default,
    now: datetime | None = None,
    price_overrides: dict[str, Decimal] | None = None,
) -> dict[str, object]:
    """Fetch quotes for active symbols, persist snapshots, evaluate rules, and queue emails."""
    settings = get_settings()
    now_utc = ensure_utc(now or datetime.now(UTC))
    normalized_overrides = {
        k.strip().upper(): Decimal(str(v))
        for k, v in (price_overrides or {}).items()
        if k and k.strip()
    }

    redis_client: Redis | None = None
    owns_redis = False
    if market_data_service is None:
        if not _is_vercel_serverless_without_redis():
            redis_client = Redis.from_url(
                settings.redis_url,
                socket_connect_timeout=2,
                socket_timeout=2,
            )
            owns_redis = True
        provider = build_market_data_provider(settings)
        market_data_service = CachedMarketDataService(
            provider=provider,
            redis_client=redis_client,
            cache_ttl_seconds=settings.price_cache_ttl_seconds,
        )

    try:
        with session_factory() as session:
            active_symbols = list(
                session.scalars(
                    select(AlertRule.symbol)
                    .where(
                        or_(
                            AlertRule.status == RuleStatus.ARMED,
                            and_(
                                AlertRule.status == RuleStatus.COOLDOWN,
                                or_(
                                    AlertRule.cooldown_until.is_(None),
                                    AlertRule.cooldown_until <= now_utc,
                                    AlertRule.rule_type.in_(
                                        [RuleType.PCT_CHANGE_UP, RuleType.PCT_CHANGE_DOWN]
                                    ),
                                ),
                            ),
                        )
                    )
                    .distinct()
                ).all()
            )

        unique_symbols = list(
            dict.fromkeys(s.strip().upper() for s in active_symbols if s and s.strip())
        )
        if not unique_symbols:
            return {
                "symbols_checked": 0,
                "skipped_symbols": 0,
                "rules_evaluated": 0,
                "alerts_triggered": 0,
                "event_ids": [],
            }

        symbols_to_fetch = [s for s in unique_symbols if s not in normalized_overrides]
        quotes = market_data_service.get_quotes(symbols_to_fetch) if symbols_to_fetch else {}
        quotes.update(normalized_overrides)

        skipped_symbols = 0
        rules_evaluated = 0
        triggered_event_ids: list[str] = []

        for symbol in unique_symbols:
            current_price = quotes.get(symbol)
            if current_price is None or current_price <= Decimal("0"):
                logger.warning(
                    "Skipping evaluation for %s due to missing/non-positive quote: %r",
                    symbol,
                    current_price,
                )
                skipped_symbols += 1
                continue

            pending_event_ids: list[str] = []
            with session_factory() as session:
                rules = list(
                    session.scalars(
                        select(AlertRule)
                        .where(
                            AlertRule.symbol == symbol,
                            AlertRule.status.in_([RuleStatus.ARMED, RuleStatus.COOLDOWN]),
                        )
                        .with_for_update(skip_locked=True)
                    ).all()
                )

                pct_windows = [
                    r.window_minutes
                    for r in rules
                    if r.rule_type in (RuleType.PCT_CHANGE_UP, RuleType.PCT_CHANGE_DOWN)
                    and r.window_minutes is not None
                    and r.window_minutes > 0
                ]
                price_points: list[PricePoint] = []
                if pct_windows:
                    max_window = max(pct_windows)
                    window_start = now_utc - timedelta(minutes=max_window)
                    snap_rows = session.scalars(
                        select(PriceSnapshot)
                        .where(
                            PriceSnapshot.symbol == symbol,
                            PriceSnapshot.fetched_at >= window_start,
                            PriceSnapshot.fetched_at <= now_utc,
                        )
                        .order_by(PriceSnapshot.fetched_at.asc())
                    ).all()
                    price_points = [
                        PricePoint(price=row.price, fetched_at=row.fetched_at) for row in snap_rows
                    ]

                session.add(
                    PriceSnapshot(
                        symbol=symbol,
                        price=current_price,
                        fetched_at=now_utc,
                    )
                )

                for rule in rules:
                    result = evaluate_rule(
                        _to_rule_snapshot(rule),
                        current_price=current_price,
                        now=now_utc,
                        snapshots=price_points,
                    )
                    rules_evaluated += 1

                    if result.triggered:
                        rule.status = RuleStatus.COOLDOWN
                        rule.last_triggered_at = result.last_triggered_at
                        rule.cooldown_until = result.cooldown_until

                        event = AlertEvent(
                            rule_id=rule.id,
                            symbol=rule.symbol,
                            triggered_price=current_price,
                            baseline_price=result.baseline_price,
                            pct_change=result.pct_change,
                            message=result.message or f"Alert triggered for {rule.symbol}",
                            delivery_status=DeliveryStatus.PENDING,
                            triggered_at=now_utc,
                        )
                        session.add(event)
                        session.flush()
                        pending_event_ids.append(str(event.id))
                    elif result.status_changed:
                        rule.status = result.next_status
                        rule.cooldown_until = result.cooldown_until

                session.commit()

            for event_id in pending_event_ids:
                enqueue_email_fn(event_id)
                triggered_event_ids.append(event_id)

        return {
            "symbols_checked": len(unique_symbols),
            "skipped_symbols": skipped_symbols,
            "rules_evaluated": rules_evaluated,
            "alerts_triggered": len(triggered_event_ids),
            "event_ids": triggered_event_ids,
        }
    finally:
        if owns_redis and redis_client is not None:
            redis_client.close()


def _mark_event_failed(
    session_factory: sessionmaker[Session],
    event_uuid: UUID,
    error_message: str,
) -> None:
    with session_factory() as session:
        event = session.get(AlertEvent, event_uuid)
        if event is not None and event.delivery_status != DeliveryStatus.SENT:
            event.delivery_status = DeliveryStatus.FAILED
            event.error_message = error_message[:1000]
            session.commit()


def _record_retry_error(
    session_factory: sessionmaker[Session],
    event_uuid: UUID,
    error_message: str,
) -> None:
    with session_factory() as session:
        event = session.get(AlertEvent, event_uuid)
        if event is not None and event.delivery_status == DeliveryStatus.PENDING:
            event.error_message = error_message[:1000]
            session.commit()


def deliver_alert_email(
    event_id: str,
    *,
    session_factory: sessionmaker[Session] = SessionLocal,
    notifier: Notifier | None = None,
    reraise_transient: bool = False,
) -> dict[str, str]:
    """Load an AlertEvent and deliver its email notification via the configured Notifier."""
    event_uuid = UUID(event_id)

    with session_factory() as session:
        event = session.scalar(
            select(AlertEvent)
            .options(joinedload(AlertEvent.rule))
            .where(AlertEvent.id == event_uuid)
        )
        if event is None:
            logger.warning("AlertEvent %s not found; skipping delivery", event_id)
            return {"status": "not_found", "event_id": event_id}

        if event.delivery_status == DeliveryStatus.SENT:
            return {"status": "already_sent", "event_id": event_id}

        to_email = event.rule.email
        symbol = event.symbol
        message = event.message
        triggered_price = event.triggered_price
        triggered_at = ensure_utc(event.triggered_at)

    active_notifier = notifier or build_notifier(get_settings())
    subject = f"[Stock Scout] {symbol} Alert Triggered"
    body_text = (
        f"{message}\n\n"
        f"Symbol: {symbol}\n"
        f"Triggered Price: ${triggered_price}\n"
        f"Triggered At: {triggered_at.isoformat()}\n"
    )
    body_html = (
        f"<h3>Stock Scout Alert: {escape(symbol)}</h3>"
        f"<p>{escape(message)}</p>"
        f"<ul>"
        f"<li><strong>Symbol:</strong> {escape(symbol)}</li>"
        f"<li><strong>Triggered Price:</strong> ${escape(str(triggered_price))}</li>"
        f"<li><strong>Triggered At:</strong> {escape(triggered_at.isoformat())}</li>"
        f"</ul>"
    )

    try:
        active_notifier.send_alert(
            to_email=to_email,
            subject=subject,
            body_text=body_text,
            body_html=body_html,
        )
    except PermanentNotificationError as exc:
        logger.error("Permanent email failure for event %s: %s", event_id, exc)
        _mark_event_failed(session_factory, event_uuid, str(exc))
        return {"status": "failed", "event_id": event_id, "error": str(exc)}
    except TransientNotificationError as exc:
        logger.warning("Transient email failure for event %s: %s", event_id, exc)
        if reraise_transient:
            raise
        _mark_event_failed(session_factory, event_uuid, str(exc))
        return {"status": "failed", "event_id": event_id, "error": str(exc)}
    except Exception as exc:
        logger.exception("Unexpected email failure for event %s", event_id)
        if reraise_transient:
            raise TransientNotificationError(str(exc)) from exc
        _mark_event_failed(session_factory, event_uuid, str(exc))
        return {"status": "failed", "event_id": event_id, "error": str(exc)}

    sent_at = datetime.now(UTC)
    with session_factory() as session:
        event = session.get(AlertEvent, event_uuid)
        if event is not None:
            event.delivery_status = DeliveryStatus.SENT
            event.sent_at = sent_at
            event.error_message = None
            session.commit()

    return {"status": "sent", "event_id": event_id}


@celery_app.task(name="app.workers.tasks.fetch_and_evaluate_prices")
def fetch_and_evaluate_prices() -> dict[str, object]:
    """Scheduled Celery Beat task to poll stock quotes and evaluate alert rules."""
    return run_evaluation_cycle()


@celery_app.task(
    name="app.workers.tasks.send_alert_email",
    bind=True,
    max_retries=3,
)
def send_alert_email(self, event_id: str) -> dict[str, str]:
    """Background Celery task to deliver alert email notifications with exponential backoff."""
    try:
        return deliver_alert_email(event_id, reraise_transient=True)
    except TransientNotificationError as exc:
        if self.request.retries >= self.max_retries:
            logger.error(
                "Exhausted %d retries for alert event %s: %s",
                self.max_retries,
                event_id,
                exc,
            )
            _mark_event_failed(SessionLocal, UUID(event_id), str(exc))
            return {"status": "failed", "event_id": event_id, "error": str(exc)}

        _record_retry_error(SessionLocal, UUID(event_id), str(exc))
        countdown = 2**self.request.retries
        raise self.retry(exc=exc, countdown=countdown) from exc
