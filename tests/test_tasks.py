from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import MagicMock
from uuid import UUID

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.domain.evaluator import RuleStatus, RuleType
from app.models import AlertEvent, AlertRule, DeliveryStatus, PriceSnapshot
from app.services.market_data import (
    CachedMarketDataService,
    FinnhubMarketDataProvider,
    MarketDataProvider,
    MockMarketDataProvider,
    build_market_data_provider,
)
from app.services.notifier import (
    ConsoleNotifier,
    Notifier,
    PermanentNotificationError,
    ResendNotifier,
    TransientNotificationError,
    build_notifier,
)
from app.workers import tasks
from app.workers.tasks import deliver_alert_email, run_evaluation_cycle, send_alert_email
from tests.conftest import FakeRedis


class CountingProvider(MarketDataProvider):
    def __init__(self, quotes: dict[str, Decimal | None]) -> None:
        self.quotes = quotes
        self.calls: list[str] = []

    def get_quote(self, symbol: str) -> Decimal | None:
        self.calls.append(symbol)
        return self.quotes.get(symbol)


class TestMarketDataProvidersAndCache:
    def test_finnhub_retries_on_429_and_5xx(self) -> None:
        attempts = 0
        sleeps: list[float] = []

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            assert request.url.params["symbol"] == "AAPL"
            assert request.url.params["token"] == "secret-key"
            if attempts == 1:
                return httpx.Response(429, headers={"Retry-After": "1.5"})
            if attempts == 2:
                return httpx.Response(503, json={"error": "unavailable"})
            return httpx.Response(200, json={"c": 234.56, "h": 236.0, "l": 230.0})

        client = httpx.Client(transport=httpx.MockTransport(handler))
        provider = FinnhubMarketDataProvider(
            api_key="secret-key",
            max_retries=3,
            base_backoff=0.5,
            client=client,
            sleep_fn=sleeps.append,
        )

        price = provider.get_quote("aapl")
        assert price == Decimal("234.56")
        assert attempts == 3
        assert sleeps == [1.5, 1.0]

    def test_finnhub_handles_zero_price_safely(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"c": 0})

        client = httpx.Client(transport=httpx.MockTransport(handler))
        provider = FinnhubMarketDataProvider(api_key="key", client=client)
        assert provider.get_quote("UNKNOWN") is None

    def test_cached_market_data_deduplicates_and_caches(self) -> None:
        fake_redis = FakeRedis()
        provider = CountingProvider({"AAPL": Decimal("220.00"), "MSFT": Decimal("410.00")})
        service = CachedMarketDataService(
            provider=provider,
            redis_client=fake_redis,  # type: ignore[arg-type]
            cache_ttl_seconds=30,
        )

        first = service.get_quotes(["AAPL", "aapl", "MSFT", "AAPL"])
        assert first == {"AAPL": Decimal("220.00"), "MSFT": Decimal("410.00")}
        assert provider.calls == ["AAPL", "MSFT"]

        # Second call served entirely from Redis cache
        second = service.get_quotes(["AAPL", "MSFT"])
        assert second == {"AAPL": Decimal("220.00"), "MSFT": Decimal("410.00")}
        assert provider.calls == ["AAPL", "MSFT"]


class TestResendNotifier:
    def test_resend_retries_then_succeeds(self) -> None:
        attempts = 0
        sleeps: list[float] = []

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            assert request.headers["Authorization"] == "Bearer re_test"
            if attempts == 1:
                return httpx.Response(500, text="Server error")
            return httpx.Response(200, json={"id": "email_123"})

        client = httpx.Client(transport=httpx.MockTransport(handler))
        notifier = ResendNotifier(
            api_key="re_test",
            email_from="alerts@stockscout.dev",
            max_retries=2,
            base_backoff=0.25,
            client=client,
            sleep_fn=sleeps.append,
        )

        notifier.send_alert(
            to_email="user@example.com",
            subject="AAPL Alert",
            body_text="AAPL hit $220",
        )
        assert attempts == 2
        assert sleeps == [0.25]

    def test_resend_permanent_4xx_raises_without_retry(self) -> None:
        attempts = 0

        def handler(_request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            return httpx.Response(422, json={"message": "Invalid recipient"})

        client = httpx.Client(transport=httpx.MockTransport(handler))
        notifier = ResendNotifier(
            api_key="re_test",
            email_from="alerts@stockscout.dev",
            max_retries=3,
            client=client,
            sleep_fn=lambda _: None,
        )

        with pytest.raises(PermanentNotificationError):
            notifier.send_alert(
                to_email="bad",
                subject="Test",
                body_text="Body",
            )
        assert attempts == 1

    def test_resend_exhausted_5xx_raises_transient(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(503, text="Service unavailable")

        client = httpx.Client(transport=httpx.MockTransport(handler))
        notifier = ResendNotifier(
            api_key="re_test",
            email_from="alerts@stockscout.dev",
            max_retries=1,
            client=client,
            sleep_fn=lambda _: None,
        )

        with pytest.raises(TransientNotificationError):
            notifier.send_alert(
                to_email="user@example.com",
                subject="Test",
                body_text="Body",
            )


class TestEvaluationAndEmailTasks:
    def test_evaluation_cycle_deduplicates_persists_snapshots_and_enforces_cooldown(
        self,
        session_factory: sessionmaker[Session],
        fake_redis: FakeRedis,
    ) -> None:
        with session_factory() as session:
            r1 = AlertRule(
                email="one@example.com",
                symbol="AAPL",
                rule_type=RuleType.PRICE_ABOVE,
                threshold_value=Decimal("220.00"),
                cooldown_minutes=60,
                status=RuleStatus.ARMED,
            )
            r2 = AlertRule(
                email="two@example.com",
                symbol="AAPL",
                rule_type=RuleType.PRICE_ABOVE,
                threshold_value=Decimal("300.00"),
                cooldown_minutes=60,
                status=RuleStatus.ARMED,
            )
            paused = AlertRule(
                email="three@example.com",
                symbol="TSLA",
                rule_type=RuleType.PRICE_ABOVE,
                threshold_value=Decimal("10.00"),
                cooldown_minutes=60,
                status=RuleStatus.PAUSED,
            )
            session.add_all([r1, r2, paused])
            session.commit()
            r1_id, r2_id = r1.id, r2.id

        provider = CountingProvider({"AAPL": Decimal("225.00"), "TSLA": Decimal("250.00")})
        service = CachedMarketDataService(
            provider=provider,
            redis_client=fake_redis,  # type: ignore[arg-type]
            cache_ttl_seconds=0,
        )
        queued: list[str] = []
        t0 = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)

        summary1 = run_evaluation_cycle(
            session_factory=session_factory,
            market_data_service=service,
            enqueue_email_fn=queued.append,
            now=t0,
        )
        assert summary1["symbols_checked"] == 1
        assert summary1["rules_evaluated"] == 2
        assert summary1["alerts_triggered"] == 1
        assert provider.calls == ["AAPL"]  # TSLA skipped because PAUSED, AAPL deduplicated
        assert len(queued) == 1

        with session_factory() as session:
            db_r1 = session.get(AlertRule, r1_id)
            db_r2 = session.get(AlertRule, r2_id)
            assert db_r1 is not None and db_r1.status == RuleStatus.COOLDOWN
            assert db_r2 is not None and db_r2.status == RuleStatus.ARMED
            snapshots = list(session.scalars(select(PriceSnapshot)).all())
            assert len(snapshots) == 1
            assert snapshots[0].price == Decimal("225.0000")

        # Re-evaluate during cooldown -> must NOT re-trigger
        summary2 = run_evaluation_cycle(
            session_factory=session_factory,
            market_data_service=service,
            enqueue_email_fn=queued.append,
            now=t0 + timedelta(minutes=30),
        )
        assert summary2["alerts_triggered"] == 0
        assert len(queued) == 1

        # Re-evaluate after cooldown expiration -> re-arms and triggers again
        summary3 = run_evaluation_cycle(
            session_factory=session_factory,
            market_data_service=service,
            enqueue_email_fn=queued.append,
            now=t0 + timedelta(minutes=60),
        )
        assert summary3["alerts_triggered"] == 1
        assert len(queued) == 2

    def test_pct_change_rule_across_polling_cycles(
        self,
        session_factory: sessionmaker[Session],
        fake_redis: FakeRedis,
    ) -> None:
        with session_factory() as session:
            session.add(
                AlertRule(
                    email="pct@example.com",
                    symbol="NVDA",
                    rule_type=RuleType.PCT_CHANGE_UP,
                    threshold_value=Decimal("5.0"),
                    window_minutes=60,
                    cooldown_minutes=60,
                    status=RuleStatus.ARMED,
                )
            )
            session.commit()

        t0 = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
        queued: list[str] = []

        # Cycle 1: baseline snapshot $100.00
        run_evaluation_cycle(
            session_factory=session_factory,
            market_data_service=CachedMarketDataService(
                MockMarketDataProvider({"NVDA": Decimal("100.00")}),
                redis_client=fake_redis,  # type: ignore[arg-type]
                cache_ttl_seconds=0,
            ),
            enqueue_email_fn=queued.append,
            now=t0,
        )
        assert queued == []

        # Cycle 2 (15m later): $108.00 -> +8% triggers rule
        summary = run_evaluation_cycle(
            session_factory=session_factory,
            market_data_service=CachedMarketDataService(
                MockMarketDataProvider({"NVDA": Decimal("108.00")}),
                redis_client=fake_redis,  # type: ignore[arg-type]
                cache_ttl_seconds=0,
            ),
            enqueue_email_fn=queued.append,
            now=t0 + timedelta(minutes=15),
        )
        assert summary["alerts_triggered"] == 1
        assert len(queued) == 1

        with session_factory() as session:
            event = session.get(AlertEvent, UUID(queued[0]))
            assert event is not None
            assert event.baseline_price == Decimal("100.0000")
            assert event.pct_change == Decimal("8.0000")

    def test_deliver_alert_email_success_idempotency_and_failure(
        self,
        session_factory: sessionmaker[Session],
    ) -> None:
        with session_factory() as session:
            rule = AlertRule(
                email="notify@example.com",
                symbol="AAPL",
                rule_type=RuleType.PRICE_ABOVE,
                threshold_value=Decimal("200.00"),
                status=RuleStatus.COOLDOWN,
            )
            session.add(rule)
            session.flush()
            event_ok = AlertEvent(
                rule_id=rule.id,
                symbol="AAPL",
                triggered_price=Decimal("210.00"),
                message="AAPL crossed $200",
                delivery_status=DeliveryStatus.PENDING,
            )
            event_fail = AlertEvent(
                rule_id=rule.id,
                symbol="AAPL",
                triggered_price=Decimal("211.00"),
                message="AAPL crossed $200 again",
                delivery_status=DeliveryStatus.PENDING,
            )
            session.add_all([event_ok, event_fail])
            session.commit()
            ok_id, fail_id = str(event_ok.id), str(event_fail.id)

        sent_payloads: list[dict[str, object]] = []

        class RecordingNotifier(Notifier):
            def send_alert(self, *, to_email, subject, body_text, body_html=None) -> None:
                sent_payloads.append(
                    {"to_email": to_email, "subject": subject, "body_text": body_text}
                )

        res1 = deliver_alert_email(
            ok_id,
            session_factory=session_factory,
            notifier=RecordingNotifier(),
        )
        assert res1["status"] == "sent"
        assert len(sent_payloads) == 1

        # Second call is idempotent
        res2 = deliver_alert_email(
            ok_id,
            session_factory=session_factory,
            notifier=RecordingNotifier(),
        )
        assert res2["status"] == "already_sent"
        assert len(sent_payloads) == 1

        with session_factory() as session:
            db_ok = session.get(AlertEvent, UUID(ok_id))
            assert db_ok is not None
            assert db_ok.delivery_status == DeliveryStatus.SENT
            assert db_ok.sent_at is not None

        class FailingNotifier(Notifier):
            def send_alert(self, *, to_email, subject, body_text, body_html=None) -> None:
                raise PermanentNotificationError("Invalid domain")

        res_fail = deliver_alert_email(
            fail_id,
            session_factory=session_factory,
            notifier=FailingNotifier(),
        )
        assert res_fail["status"] == "failed"
        with session_factory() as session:
            db_fail = session.get(AlertEvent, UUID(fail_id))
            assert db_fail is not None
            assert db_fail.delivery_status == DeliveryStatus.FAILED
            assert "Invalid domain" in (db_fail.error_message or "")

    def test_send_alert_email_celery_retry_and_exhaustion(
        self,
        monkeypatch: pytest.MonkeyPatch,
        session_factory: sessionmaker[Session],
    ) -> None:
        with session_factory() as session:
            rule = AlertRule(
                email="retry@example.com",
                symbol="MSFT",
                rule_type=RuleType.PRICE_ABOVE,
                threshold_value=Decimal("400.00"),
            )
            session.add(rule)
            session.flush()
            event = AlertEvent(
                rule_id=rule.id,
                symbol="MSFT",
                triggered_price=Decimal("410.00"),
                message="MSFT hit $410",
                delivery_status=DeliveryStatus.PENDING,
            )
            session.add(event)
            session.commit()
            event_id = str(event.id)

        monkeypatch.setattr(tasks, "SessionLocal", session_factory)

        def raise_transient(*_args, **_kwargs):
            raise TransientNotificationError("Temporary 503")

        monkeypatch.setattr(tasks, "deliver_alert_email", raise_transient)

        # Retry 0 triggers self.retry with countdown=1 and stores transient error
        retry_sentinel = RuntimeError("celery-retry-invoked")
        mock_retry = MagicMock(side_effect=retry_sentinel)
        monkeypatch.setattr(send_alert_email, "retry", mock_retry)
        send_alert_email.push_request(retries=0)
        try:
            with pytest.raises(RuntimeError, match="celery-retry-invoked"):
                send_alert_email.run(event_id)
            mock_retry.assert_called_once()
            assert mock_retry.call_args.kwargs["countdown"] == 1
        finally:
            send_alert_email.pop_request()

        with session_factory() as session:
            pending_event = session.get(AlertEvent, UUID(event_id))
            assert pending_event is not None
            assert pending_event.delivery_status == DeliveryStatus.PENDING
            assert "Temporary 503" in (pending_event.error_message or "")

        # Max retries exhausted -> marks FAILED in DB
        send_alert_email.push_request(retries=send_alert_email.max_retries)
        try:
            result = send_alert_email.run(event_id)
        finally:
            send_alert_email.pop_request()

        assert result["status"] == "failed"
        with session_factory() as session:
            db_event = session.get(AlertEvent, UUID(event_id))
            assert db_event is not None
            assert db_event.delivery_status == DeliveryStatus.FAILED
            assert "Temporary 503" in (db_event.error_message or "")

    def test_unexpired_price_cooldown_skips_market_data_polling(
        self,
        session_factory: sessionmaker[Session],
        fake_redis: FakeRedis,
    ) -> None:
        now = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
        with session_factory() as session:
            session.add(
                AlertRule(
                    email="cool@example.com",
                    symbol="META",
                    rule_type=RuleType.PRICE_ABOVE,
                    threshold_value=Decimal("500.00"),
                    cooldown_minutes=60,
                    status=RuleStatus.COOLDOWN,
                    last_triggered_at=now - timedelta(minutes=10),
                    cooldown_until=now + timedelta(minutes=50),
                )
            )
            session.commit()

        provider = CountingProvider({"META": Decimal("590.00")})
        service = CachedMarketDataService(
            provider=provider,
            redis_client=fake_redis,  # type: ignore[arg-type]
            cache_ttl_seconds=0,
        )
        summary = run_evaluation_cycle(
            session_factory=session_factory,
            market_data_service=service,
            enqueue_email_fn=lambda _eid: None,
            now=now,
        )
        assert summary["symbols_checked"] == 0
        assert provider.calls == []


class TestProviderFallbacksAndBatching:
    def test_factories_fall_back_safely_when_api_keys_missing(self) -> None:
        unconfigured = Settings(
            market_data_provider="finnhub",
            finnhub_api_key="your_finnhub_key",
            notifier_provider="resend",
            resend_api_key="",
        )
        assert isinstance(build_market_data_provider(unconfigured), MockMarketDataProvider)
        assert isinstance(build_notifier(unconfigured), ConsoleNotifier)

        configured = Settings(
            market_data_provider="finnhub",
            finnhub_api_key="real-fh-key",
            notifier_provider="resend",
            resend_api_key="real-re-key",
        )
        assert isinstance(build_market_data_provider(configured), FinnhubMarketDataProvider)
        assert isinstance(build_notifier(configured), ResendNotifier)

    def test_finnhub_batch_quotes_partial_failure(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.params["symbol"] == "AAPL":
                return httpx.Response(200, json={"c": 225.25})
            return httpx.Response(404, json={"error": "not found"})

        client = httpx.Client(transport=httpx.MockTransport(handler))
        provider = FinnhubMarketDataProvider(api_key="key", max_retries=0, client=client)
        quotes = provider.get_quotes(["AAPL", "BAD", "aapl"])
        assert quotes == {"AAPL": Decimal("225.25"), "BAD": None}
