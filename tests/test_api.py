from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.domain.evaluator import RuleStatus
from app.models import AlertEvent, DeliveryStatus
from tests.conftest import FakeRedis


class TestHealthEndpoint:
    def test_health_ok(self, client: TestClient) -> None:
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json() == {"status": "ok", "database": "ok", "redis": "ok"}

    def test_health_degraded_when_redis_down(
        self,
        client: TestClient,
        fake_redis: FakeRedis,
    ) -> None:
        fake_redis.healthy = False
        response = client.get("/health")
        assert response.status_code == 503
        body = response.json()
        assert body["status"] == "degraded"
        assert body["database"] == "ok"
        assert "error:" in body["redis"]


class TestRulesCrudAndValidation:
    def test_create_list_get_update_pause_and_delete_rule(
        self,
        client: TestClient,
        session_factory: sessionmaker[Session],
    ) -> None:
        create_resp = client.post(
            "/api/v1/rules",
            json={
                "email": "trader@example.com",
                "symbol": " aapl ",
                "rule_type": "PRICE_ABOVE",
                "threshold_value": "200.00",
                "cooldown_minutes": 30,
            },
        )
        assert create_resp.status_code == 201
        created = create_resp.json()
        rule_id = created["id"]
        assert created["symbol"] == "AAPL"
        assert created["status"] == "ARMED"
        assert Decimal(created["threshold_value"]) == Decimal("200.0000")
        assert created["cooldown_minutes"] == 30

        # Create second rule to test filtering
        second_resp = client.post(
            "/api/v1/rules",
            json={
                "email": "trader@example.com",
                "symbol": "MSFT",
                "rule_type": "PCT_CHANGE_UP",
                "threshold_value": "5.0",
                "window_minutes": 60,
            },
        )
        assert second_resp.status_code == 201

        # List all & filter by symbol
        all_resp = client.get("/api/v1/rules")
        assert all_resp.status_code == 200
        assert len(all_resp.json()) == 2

        filtered_resp = client.get("/api/v1/rules", params={"symbol": "aapl", "status": "ARMED"})
        assert filtered_resp.status_code == 200
        assert len(filtered_resp.json()) == 1
        assert filtered_resp.json()[0]["id"] == rule_id

        # Get single
        get_resp = client.get(f"/api/v1/rules/{rule_id}")
        assert get_resp.status_code == 200
        assert get_resp.json()["symbol"] == "AAPL"

        # Update threshold & pause
        patch_resp = client.patch(
            f"/api/v1/rules/{rule_id}",
            json={"threshold_value": "250.50", "cooldown_minutes": 45, "status": "PAUSED"},
        )
        assert patch_resp.status_code == 200
        patched = patch_resp.json()
        assert Decimal(patched["threshold_value"]) == Decimal("250.5000")
        assert patched["cooldown_minutes"] == 45
        assert patched["status"] == "PAUSED"

        # Filter by PAUSED
        paused_resp = client.get("/api/v1/rules", params={"status": "PAUSED"})
        assert paused_resp.status_code == 200
        assert [r["id"] for r in paused_resp.json()] == [rule_id]

        # Resume rule
        resume_resp = client.patch(f"/api/v1/rules/{rule_id}", json={"status": "ARMED"})
        assert resume_resp.status_code == 200
        assert resume_resp.json()["status"] == "ARMED"

        # Add an alert event and verify DELETE cascades
        with session_factory() as session:
            session.add(
                AlertEvent(
                    rule_id=UUID(rule_id),
                    symbol="AAPL",
                    triggered_price=Decimal("260.00"),
                    message="Triggered",
                    delivery_status=DeliveryStatus.PENDING,
                )
            )
            session.commit()

        delete_resp = client.delete(f"/api/v1/rules/{rule_id}")
        assert delete_resp.status_code == 204
        assert client.get(f"/api/v1/rules/{rule_id}").status_code == 404

        events_resp = client.get("/api/v1/events", params={"rule_id": rule_id})
        assert events_resp.status_code == 200
        assert events_resp.json()["total"] == 0

    def test_validation_errors(self, client: TestClient) -> None:
        # Missing window_minutes for PCT_CHANGE_UP
        resp = client.post(
            "/api/v1/rules",
            json={
                "email": "trader@example.com",
                "symbol": "AAPL",
                "rule_type": "PCT_CHANGE_UP",
                "threshold_value": "5.0",
            },
        )
        assert resp.status_code == 422

        # window_minutes provided for PRICE_ABOVE
        resp = client.post(
            "/api/v1/rules",
            json={
                "email": "trader@example.com",
                "symbol": "AAPL",
                "rule_type": "PRICE_ABOVE",
                "threshold_value": "200.0",
                "window_minutes": 60,
            },
        )
        assert resp.status_code == 422

        # Invalid symbol & negative threshold
        resp = client.post(
            "/api/v1/rules",
            json={
                "email": "trader@example.com",
                "symbol": "AAPL$$",
                "rule_type": "PRICE_ABOVE",
                "threshold_value": "-5.0",
            },
        )
        assert resp.status_code == 422

        # Non-existent rule
        missing = uuid4()
        assert client.get(f"/api/v1/rules/{missing}").status_code == 404
        patch_missing = client.patch(f"/api/v1/rules/{missing}", json={"status": "PAUSED"})
        assert patch_missing.status_code == 404
        assert client.delete(f"/api/v1/rules/{missing}").status_code == 404

    def test_patch_rejects_window_on_price_rule(self, client: TestClient) -> None:
        create_resp = client.post(
            "/api/v1/rules",
            json={
                "email": "trader@example.com",
                "symbol": "NVDA",
                "rule_type": "PRICE_BELOW",
                "threshold_value": "120.00",
            },
        )
        rule_id = create_resp.json()["id"]
        patch_resp = client.patch(f"/api/v1/rules/{rule_id}", json={"window_minutes": 30})
        assert patch_resp.status_code == 422


class TestEventsAndDevEvaluateEndpoints:
    def test_events_pagination_and_manual_evaluate(
        self,
        client: TestClient,
        session_factory: sessionmaker[Session],
    ) -> None:
        # Mock price for AAPL is 228.50 -> rule >= 200.00 triggers on evaluate-now
        rule_resp = client.post(
            "/api/v1/rules",
            json={
                "email": "alerts@example.com",
                "symbol": "AAPL",
                "rule_type": "PRICE_ABOVE",
                "threshold_value": "200.00",
                "cooldown_minutes": 60,
            },
        )
        assert rule_resp.status_code == 201
        rule_id = rule_resp.json()["id"]

        eval_resp = client.post("/api/v1/dev/evaluate-now")
        assert eval_resp.status_code == 200
        summary = eval_resp.json()
        assert summary["symbols_checked"] == 1
        assert summary["rules_evaluated"] == 1
        assert summary["alerts_triggered"] == 1
        assert len(summary["event_ids"]) == 1

        # Rule should now be in COOLDOWN
        updated_rule = client.get(f"/api/v1/rules/{rule_id}").json()
        assert updated_rule["status"] == RuleStatus.COOLDOWN

        # Insert older event directly to test newest-first pagination
        with session_factory() as session:
            session.add(
                AlertEvent(
                    rule_id=UUID(rule_id),
                    symbol="AAPL",
                    triggered_price=Decimal("205.00"),
                    message="Older event",
                    delivery_status=DeliveryStatus.SENT,
                    triggered_at=datetime.now(UTC) - timedelta(hours=2),
                )
            )
            session.commit()

        page1 = client.get("/api/v1/events", params={"limit": 1, "offset": 0})
        assert page1.status_code == 200
        p1_json = page1.json()
        assert p1_json["total"] == 2
        assert p1_json["limit"] == 1
        assert p1_json["offset"] == 0
        assert len(p1_json["items"]) == 1
        assert p1_json["items"][0]["id"] == summary["event_ids"][0]

        page2 = client.get("/api/v1/events", params={"limit": 1, "offset": 1})
        assert page2.status_code == 200
        assert page2.json()["items"][0]["message"] == "Older event"

        sent_only = client.get("/api/v1/events", params={"delivery_status": "SENT"})
        assert sent_only.status_code == 200
        assert sent_only.json()["total"] == 1
        assert sent_only.json()["items"][0]["message"] == "Older event"

    def test_manual_evaluate_with_price_overrides_and_request_headers(
        self,
        client: TestClient,
    ) -> None:
        root_resp = client.get("/", headers={"X-Request-ID": "trace-123"})
        assert root_resp.status_code == 200
        assert root_resp.headers["X-Request-ID"] == "trace-123"
        assert "X-Process-Time-Ms" in root_resp.headers
        assert root_resp.json()["health"] == "/health"

        # Blank symbol query param rejected
        assert client.get("/api/v1/rules", params={"symbol": "   "}).status_code == 422

        # Create PRICE_ABOVE rule above default mock price ($228.50)
        rule_resp = client.post(
            "/api/v1/rules",
            json={
                "email": "override@example.com",
                "symbol": "AAPL",
                "rule_type": "PRICE_ABOVE",
                "threshold_value": "250.00",
            },
        )
        assert rule_resp.status_code == 201

        # Default mock price does not trigger
        no_trigger = client.post("/api/v1/dev/evaluate-now")
        assert no_trigger.status_code == 200
        assert no_trigger.json()["alerts_triggered"] == 0

        # Invalid negative override rejected
        bad_override = client.post(
            "/api/v1/dev/evaluate-now",
            json={"price_overrides": {"AAPL": "-5.0"}},
        )
        assert bad_override.status_code == 422

        # Valid override triggers alert immediately
        triggered = client.post(
            "/api/v1/dev/evaluate-now",
            json={"price_overrides": {"aapl": "260.00"}},
        )
        assert triggered.status_code == 200
        assert triggered.json()["alerts_triggered"] == 1
