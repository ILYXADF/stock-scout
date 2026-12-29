from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from decimal import Decimal, InvalidOperation

import httpx
from redis import Redis
from redis.exceptions import RedisError

from app.config import Settings

logger = logging.getLogger(__name__)

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


class MarketDataError(Exception):
    """Raised when market data retrieval fails fatally."""


class MarketDataProvider(ABC):
    """Abstract interface for fetching stock price quotes."""

    @abstractmethod
    def get_quote(self, symbol: str) -> Decimal | None:
        """Fetch latest positive price for a single symbol, or None if unavailable."""

    def get_quotes(self, symbols: Sequence[str]) -> dict[str, Decimal | None]:
        """Fetch quotes for unique normalized symbols."""
        unique_symbols = list(dict.fromkeys(s.strip().upper() for s in symbols if s and s.strip()))
        return {symbol: self.get_quote(symbol) for symbol in unique_symbols}


def _compute_retry_delay(
    attempt: int,
    base_backoff: float,
    response: httpx.Response | None = None,
) -> float:
    if response is not None and response.status_code == 429:
        retry_after = response.headers.get("Retry-After")
        if retry_after is not None:
            try:
                parsed = float(retry_after)
                if parsed >= 0:
                    return min(parsed, 30.0)
            except ValueError:
                pass
    return float(base_backoff * (2**attempt))


def request_with_backoff(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    max_retries: int = 3,
    base_backoff: float = 0.5,
    sleep_fn: Callable[[float], None] = time.sleep,
    **kwargs: object,
) -> httpx.Response:
    """Execute an HTTP request with exponential backoff on 429/5xx and transport errors."""
    last_exc: Exception | None = None
    last_response: httpx.Response | None = None

    for attempt in range(max_retries + 1):
        try:
            response = client.request(method, url, **kwargs)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_exc = exc
            if attempt >= max_retries:
                raise
            delay = _compute_retry_delay(attempt, base_backoff)
            logger.warning(
                "HTTP request error (%s %s), retrying in %.2fs (attempt %d/%d): %s",
                method,
                url,
                delay,
                attempt + 1,
                max_retries,
                exc,
            )
            sleep_fn(delay)
            continue

        if response.status_code in RETRYABLE_STATUS_CODES and attempt < max_retries:
            last_response = response
            delay = _compute_retry_delay(attempt, base_backoff, response)
            logger.warning(
                "Retryable HTTP %d from %s %s, retrying in %.2fs (attempt %d/%d)",
                response.status_code,
                method,
                url,
                delay,
                attempt + 1,
                max_retries,
            )
            response.close()
            sleep_fn(delay)
            continue

        return response

    if last_response is not None:
        return last_response
    assert last_exc is not None
    raise last_exc


class FinnhubMarketDataProvider(MarketDataProvider):
    """Finnhub REST API quote provider with retry and exponential backoff."""

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = "https://finnhub.io/api/v1",
        timeout: float = 10.0,
        max_retries: int = 3,
        base_backoff: float = 0.5,
        client: httpx.Client | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries
        self.base_backoff = base_backoff
        self._external_client = client
        self._sleep_fn = sleep_fn

    def get_quotes(self, symbols: Sequence[str]) -> dict[str, Decimal | None]:
        """Fetch quotes for unique normalized symbols over a shared HTTP connection pool."""
        unique_symbols = list(dict.fromkeys(s.strip().upper() for s in symbols if s and s.strip()))
        if not unique_symbols:
            return {}

        if self._external_client is not None:
            return {
                symbol: self._fetch_with_client(self._external_client, symbol)
                for symbol in unique_symbols
            }

        with httpx.Client(timeout=self.timeout) as client:
            return {symbol: self._fetch_with_client(client, symbol) for symbol in unique_symbols}

    def get_quote(self, symbol: str) -> Decimal | None:
        normalized = symbol.strip().upper()
        if not normalized:
            return None

        if self._external_client is not None:
            return self._fetch_with_client(self._external_client, normalized)

        with httpx.Client(timeout=self.timeout) as client:
            return self._fetch_with_client(client, normalized)

    def _fetch_with_client(self, client: httpx.Client, normalized: str) -> Decimal | None:
        url = f"{self.base_url}/quote"
        params = {"symbol": normalized, "token": self.api_key}

        try:
            response = request_with_backoff(
                client,
                "GET",
                url,
                max_retries=self.max_retries,
                base_backoff=self.base_backoff,
                sleep_fn=self._sleep_fn,
                params=params,
            )
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("Failed to fetch Finnhub quote for %s: %s", normalized, exc)
            return None

        raw_price = payload.get("c") if isinstance(payload, dict) else None
        if raw_price is None:
            logger.warning("Missing current price 'c' in Finnhub payload for %s", normalized)
            return None

        try:
            price = Decimal(str(raw_price))
        except InvalidOperation:
            logger.warning("Non-numeric price for %s from Finnhub: %r", normalized, raw_price)
            return None

        if price <= Decimal("0"):
            logger.warning("Non-positive price for %s from Finnhub: %s", normalized, price)
            return None

        return price


class YahooFinanceMarketDataProvider(MarketDataProvider):
    """Live stock quote provider using Yahoo Finance's public chart endpoint (no API key needed)."""

    def __init__(
        self,
        *,
        base_url: str = "https://query1.finance.yahoo.com/v8/finance/chart",
        timeout: float = 10.0,
        max_retries: int = 2,
        base_backoff: float = 0.5,
        client: httpx.Client | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries
        self.base_backoff = base_backoff
        self._external_client = client
        self._sleep_fn = sleep_fn

    def get_quotes(self, symbols: Sequence[str]) -> dict[str, Decimal | None]:
        unique_symbols = list(dict.fromkeys(s.strip().upper() for s in symbols if s and s.strip()))
        if not unique_symbols:
            return {}
        if self._external_client is not None:
            return {s: self._fetch_with_client(self._external_client, s) for s in unique_symbols}
        with httpx.Client(timeout=self.timeout) as client:
            return {s: self._fetch_with_client(client, s) for s in unique_symbols}

    def get_quote(self, symbol: str) -> Decimal | None:
        normalized = symbol.strip().upper()
        if not normalized:
            return None
        if self._external_client is not None:
            return self._fetch_with_client(self._external_client, normalized)
        with httpx.Client(timeout=self.timeout) as client:
            return self._fetch_with_client(client, normalized)

    def _fetch_with_client(self, client: httpx.Client, normalized: str) -> Decimal | None:
        url = f"{self.base_url}/{normalized}"
        headers = {
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
            "Accept": "application/json",
        }
        try:
            response = request_with_backoff(
                client,
                "GET",
                url,
                max_retries=self.max_retries,
                base_backoff=self.base_backoff,
                sleep_fn=self._sleep_fn,
                headers=headers,
                params={"interval": "1m", "range": "1d"},
            )
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("Failed to fetch Yahoo Finance quote for %s: %s", normalized, exc)
            return None

        try:
            meta = payload["chart"]["result"][0]["meta"]
            raw_price = meta.get("regularMarketPrice") or meta.get("previousClose")
        except (KeyError, IndexError, TypeError):
            logger.warning("Unexpected Yahoo Finance payload for %s", normalized)
            return None

        if raw_price is None:
            return None
        try:
            price = Decimal(str(raw_price))
        except InvalidOperation:
            return None
        return price if price > Decimal("0") else None


class MockMarketDataProvider(MarketDataProvider):
    """Offline deterministic market data provider for local dev and testing."""

    DEFAULT_PRICES: dict[str, Decimal] = {
        "AAPL": Decimal("228.5000"),
        "MSFT": Decimal("425.0000"),
        "GOOGL": Decimal("182.0000"),
        "AMZN": Decimal("215.0000"),
        "NVDA": Decimal("138.0000"),
        "TSLA": Decimal("255.0000"),
        "META": Decimal("590.0000"),
        "SPY": Decimal("595.0000"),
    }

    def __init__(self, prices: dict[str, Decimal] | None = None) -> None:
        self._prices: dict[str, Decimal] = {
            **self.DEFAULT_PRICES,
            **{k.strip().upper(): Decimal(str(v)) for k, v in (prices or {}).items()},
        }

    def get_quote(self, symbol: str) -> Decimal | None:
        normalized = symbol.strip().upper()
        if not normalized:
            return None

        if normalized in self._prices:
            price = self._prices[normalized]
        else:
            # Deterministic synthetic price in [50.00, 449.00] for unknown symbols
            digest = sum(ord(ch) for ch in normalized)
            price = Decimal(f"{50 + (digest % 400)}.0000")

        if price <= Decimal("0"):
            logger.warning("Mock price for %s is non-positive (%s); skipping", normalized, price)
            return None
        return price


class CachedMarketDataService:
    """Coordinates deduplicated symbol fetching with a Redis short-TTL quote cache."""

    def __init__(
        self,
        provider: MarketDataProvider,
        redis_client: Redis | None = None,
        cache_ttl_seconds: int = 30,
    ) -> None:
        self.provider = provider
        self.redis_client = redis_client
        self.cache_ttl_seconds = cache_ttl_seconds

    @staticmethod
    def _cache_key(symbol: str) -> str:
        return f"quote:{symbol}"

    def get_quotes(self, symbols: Sequence[str]) -> dict[str, Decimal | None]:
        unique_symbols = list(dict.fromkeys(s.strip().upper() for s in symbols if s and s.strip()))
        if not unique_symbols:
            return {}

        results: dict[str, Decimal | None] = {}
        cache_misses: list[str] = []

        for symbol in unique_symbols:
            cached_price = self._read_cache(symbol)
            if cached_price is not None:
                results[symbol] = cached_price
            else:
                cache_misses.append(symbol)

        if cache_misses:
            fetched = self.provider.get_quotes(cache_misses)
            for symbol in cache_misses:
                price = fetched.get(symbol)
                if price is not None and price > Decimal("0"):
                    results[symbol] = price
                    self._write_cache(symbol, price)
                else:
                    if price is not None and price <= Decimal("0"):
                        logger.warning("Ignoring non-positive price %s for %s", price, symbol)
                    results[symbol] = None

        return results

    def _read_cache(self, symbol: str) -> Decimal | None:
        if self.redis_client is None or self.cache_ttl_seconds <= 0:
            return None
        try:
            raw = self.redis_client.get(self._cache_key(symbol))
        except RedisError as exc:
            logger.warning("Redis cache read failed for %s: %s", symbol, exc)
            return None

        if raw is None:
            return None

        try:
            value = raw.decode() if isinstance(raw, bytes) else str(raw)
            parsed = Decimal(value)
            return parsed if parsed > Decimal("0") else None
        except (InvalidOperation, UnicodeDecodeError):
            return None

    def _write_cache(self, symbol: str, price: Decimal) -> None:
        if self.redis_client is None or self.cache_ttl_seconds <= 0:
            return
        try:
            self.redis_client.set(
                self._cache_key(symbol),
                str(price),
                ex=self.cache_ttl_seconds,
            )
        except RedisError as exc:
            logger.warning("Redis cache write failed for %s: %s", symbol, exc)


def build_market_data_provider(settings: Settings) -> MarketDataProvider:
    """Instantiate the configured market data provider, falling back to Mock if unconfigured."""
    if settings.market_data_provider == "yahoo":
        return YahooFinanceMarketDataProvider(
            timeout=settings.http_timeout_seconds,
            max_retries=settings.http_max_retries,
        )
    if settings.market_data_provider == "finnhub":
        key = settings.finnhub_api_key.strip()
        if not key or key == "your_finnhub_key":
            logger.warning(
                "MARKET_DATA_PROVIDER=finnhub requested without FINNHUB_API_KEY; "
                "falling back to MockMarketDataProvider."
            )
            return MockMarketDataProvider()
        return FinnhubMarketDataProvider(
            api_key=key,
            timeout=settings.http_timeout_seconds,
            max_retries=settings.http_max_retries,
        )
    return MockMarketDataProvider()
