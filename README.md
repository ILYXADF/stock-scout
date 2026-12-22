# Stock Scout & Alerting Service

A Dockerized, stateful backend service that monitors stock prices, evaluates user-defined alert rules (price thresholds and rolling percentage moves), prevents duplicate alert spam with a cooldown state machine, and dispatches email notifications asynchronously.

## Architecture

```text
                       +------------------------+
                       |   REST API Clients     |
                       +-----------+------------+
                                   | HTTP
                                   v
+----------------+     +-----------+------------+     +--------------------+
|  Celery Beat   |     |     FastAPI (api)      |     |   Finnhub API /    |
| (60s schedule) |     |  /health  /api/v1/...  |     |   Mock Provider    |
+-------+--------+     +-----+------------+-----+     +---------+----------+
        |                    |            |                     ^
        | enqueue poll       | CRUD /     | manual              | HTTPS (retry +
        v                    | queries    | evaluate-now        | exp backoff)
+-------+--------------------+-----+      v                     |
|           Redis 7                |<-----+---------------------+
|  - Celery Broker & Backend       |      |
|  - Short-TTL Quote Cache (30s)   |      |
+-------+--------------------+-----+      |
        |                    ^            |
        | consume tasks      | cache      |
        v                    | r/w        |
+-------+--------------------+-----+      |
|       Celery Worker              |------+
|  - fetch_and_evaluate_prices     |
|  - send_alert_email (backoff)    |
+-------+--------------------+-----+
        |                    |
        | read/write state   | send email
        v                    v
+-------+------------+  +----+--------------------+
|   PostgreSQL 16    |  |   Resend Email API /    |
|  - alert_rules     |  |    Console Notifier     |
|  - price_snapshots |  +-------------------------+
|  - alert_events    |
+--------------------+
```

### Alert Lifecycle State Machine

Each rule transitions deterministically in [`app/domain/evaluator.py`](app/domain/evaluator.py):

```text
   +---------+   threshold met    +------------+
   |  ARMED  | -----------------> |  COOLDOWN  |
   +---------+                    +------------+
     ^    ^                             |
     |    |    now >= cooldown_until    |
     |    +-----------------------------+
     |
     |  PATCH status="ARMED" / "PAUSED"
     v
   +---------+
   | PAUSED  |  (never evaluated or polled)
   +---------+
```

- **Price Rules**: `PRICE_ABOVE` (`price >= threshold`) and `PRICE_BELOW` (`price <= threshold`).
- **Rolling Percentage Rules**: `PCT_CHANGE_UP` (`pct >= threshold`) and `PCT_CHANGE_DOWN` (`pct <= -abs(threshold)`), computed from the oldest `price_snapshot` in `[now - window_minutes, now]`.

## Tech Stack

- **API**: Python 3.12, FastAPI, Uvicorn, Pydantic v2
- **Database**: PostgreSQL 16, SQLAlchemy 2.0, Alembic (`psycopg` v3)
- **Workers & Cache**: Celery + Celery Beat, Redis 7
- **Integrations**: `httpx` with exponential backoff & `Retry-After` support for Finnhub and Resend (with `MockMarketDataProvider` and `ConsoleNotifier` fallbacks)
- **Quality & CI**: `pytest`, `pytest-asyncio`, `ruff`, GitHub Actions

## Quick Start (Docker Compose)

Start all 5 services (`postgres`, `redis`, `api`, `worker`, `beat`) with automatic Alembic migrations and offline mock/console defaults:

```bash
cp .env.example .env   # Optional: edit to configure Finnhub / Resend keys
docker compose up --build
```

Once running:
- Interactive API docs (Swagger UI): `http://localhost:8000/docs`
- Health check: `http://localhost:8000/health`

To stop services and remove volumes:

```bash
docker compose down -v
```

## Local Development & Testing

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# Run linter and unit/API/task tests (no external Postgres/Redis required)
ruff check .
pytest -v
```

Run migrations manually against PostgreSQL:

```bash
alembic upgrade head
```

## Environment Variables

| Variable | Default | Description |
| --- | --- | --- |
| `DATABASE_URL` | `postgresql+psycopg://postgres:postgres@postgres:5432/stock_scout` | PostgreSQL connection URI |
| `REDIS_URL` | `redis://redis:6379/0` | Redis URL for Celery & quote cache |
| `MARKET_DATA_PROVIDER` | `mock` | `"finnhub"` or `"mock"` |
| `FINNHUB_API_KEY` | `your_finnhub_key` | Finnhub REST API key |
| `NOTIFIER_PROVIDER` | `console` | `"resend"` or `"console"` |
| `RESEND_API_KEY` | `your_resend_key` | Resend API key |
| `EMAIL_FROM` | `alerts@yourdomain.com` | Verified sender email for Resend |
| `POLL_INTERVAL_SECONDS` | `60` | Celery Beat polling interval in seconds |
| `PRICE_CACHE_TTL_SECONDS` | `30` | Redis quote cache TTL in seconds |

## API Usage (`curl` Examples)

### 1. Check Service Health

```bash
curl -s http://localhost:8000/health | jq
```

### 2. Create a Price Threshold Rule

```bash
curl -s -X POST http://localhost:8000/api/v1/rules \
  -H "Content-Type: application/json" \
  -d '{
    "email": "investor@example.com",
    "symbol": "AAPL",
    "rule_type": "PRICE_ABOVE",
    "threshold_value": 220.00,
    "cooldown_minutes": 60
  }' | jq
```

### 3. Create a Rolling Percentage Move Rule

```bash
curl -s -X POST http://localhost:8000/api/v1/rules \
  -H "Content-Type: application/json" \
  -d '{
    "email": "investor@example.com",
    "symbol": "NVDA",
    "rule_type": "PCT_CHANGE_UP",
    "threshold_value": 5.0,
    "window_minutes": 60,
    "cooldown_minutes": 120
  }' | jq
```

### 4. List, Pause, Resume, or Update Rules

```bash
# Filter rules
curl -s "http://localhost:8000/api/v1/rules?symbol=AAPL&status=ARMED" | jq

# Update threshold and pause a rule
curl -s -X PATCH http://localhost:8000/api/v1/rules/<RULE_ID> \
  -H "Content-Type: application/json" \
  -d '{"threshold_value": 235.00, "status": "PAUSED"}' | jq

# Resume a paused rule
curl -s -X PATCH http://localhost:8000/api/v1/rules/<RULE_ID> \
  -H "Content-Type: application/json" \
  -d '{"status": "ARMED"}' | jq
```

### 5. Trigger Manual Evaluation & Inspect Alert History

```bash
# Trigger an immediate poll + evaluation cycle
curl -s -X POST http://localhost:8000/api/v1/dev/evaluate-now | jq

# Simulate a price spike or drop with optional price_overrides (great for local demos)
curl -s -X POST http://localhost:8000/api/v1/dev/evaluate-now \
  -H "Content-Type: application/json" \
  -d '{"price_overrides": {"NVDA": 150.00}}' | jq

# View paginated alert events (newest first, optional symbol / delivery_status filters)
curl -s "http://localhost:8000/api/v1/events?delivery_status=SENT&limit=20&offset=0" | jq
```

### 6. Delete a Rule

```bash
curl -i -X DELETE http://localhost:8000/api/v1/rules/<RULE_ID>
```

## Design Trade-Offs

- **Pure Domain Evaluator (`app/domain/evaluator.py`)**: Separating evaluation and cooldown transitions from SQLAlchemy/Celery makes boundary and state-machine behavior exhaustively testable with zero DB or network setup, at the small cost of converting ORM models into `RuleSnapshot` value objects.
- **Short Transactions & Post-Commit Email Enqueueing**: Market quotes are fetched outside database transactions, active rules are locked per symbol with `SELECT ... FOR UPDATE SKIP LOCKED`, and `send_alert_email` is enqueued only *after* `session.commit()` so Celery workers never observe uncommitted `alert_events` rows or contend with long network locks.
- **Symbol Deduplication + Redis Quote Cache**: Polling aggregates unique active symbols across all `ARMED`/`COOLDOWN` rules (ignoring `PAUSED` symbols) and caches quotes in Redis (`PRICE_CACHE_TTL_SECONDS`) to stay well within Finnhub's 60 calls/min free tier limit.
- **PostgreSQL `price_snapshots` vs. Redis Time-Series**: Storing historical quotes in an indexed PostgreSQL table (`(symbol, fetched_at DESC)`) keeps all alert state transactional and durable across restarts without requiring Redis TimeSeries modules; in very high-throughput deployments, adding a periodic retention job or table partitioning by `fetched_at` would keep table size bounded.
- **Provider Interfaces with Safe Fallbacks**: Abstracting `MarketDataProvider` and `Notifier` enables deterministic offline development (`MockMarketDataProvider` + `ConsoleNotifier`) while retaining strict HTTP retry/backoff behavior (`FinnhubMarketDataProvider` + `ResendNotifier`) in production.
