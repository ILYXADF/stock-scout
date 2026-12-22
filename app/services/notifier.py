from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from collections.abc import Callable

import httpx

from app.config import Settings
from app.services.market_data import RETRYABLE_STATUS_CODES, request_with_backoff

logger = logging.getLogger(__name__)


class NotificationError(Exception):
    """Base error raised when sending an alert notification fails."""


class TransientNotificationError(NotificationError):
    """Retryable notification failure (429, 5xx, network timeout)."""


class PermanentNotificationError(NotificationError):
    """Non-retryable notification failure (invalid payload, bad API key, etc.)."""


class Notifier(ABC):
    """Abstract interface for delivering alert notifications."""

    @abstractmethod
    def send_alert(
        self,
        *,
        to_email: str,
        subject: str,
        body_text: str,
        body_html: str | None = None,
    ) -> None:
        """Send an alert notification to the target recipient."""


class ConsoleNotifier(Notifier):
    """Development/fallback notifier that logs alerts to stdout/logger."""

    def send_alert(
        self,
        *,
        to_email: str,
        subject: str,
        body_text: str,
        body_html: str | None = None,
    ) -> None:
        logger.info(
            "[CONSOLE ALERT] to=%s | subject=%s | message=%s",
            to_email,
            subject,
            body_text,
        )


class ResendNotifier(Notifier):
    """Transactional email notifier backed by the Resend HTTP API."""

    def __init__(
        self,
        api_key: str,
        email_from: str,
        *,
        base_url: str = "https://api.resend.com",
        timeout: float = 10.0,
        max_retries: int = 3,
        base_backoff: float = 0.5,
        client: httpx.Client | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.api_key = api_key
        self.email_from = email_from
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries
        self.base_backoff = base_backoff
        self._external_client = client
        self._sleep_fn = sleep_fn

    def send_alert(
        self,
        *,
        to_email: str,
        subject: str,
        body_text: str,
        body_html: str | None = None,
    ) -> None:
        url = f"{self.base_url}/emails"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, object] = {
            "from": self.email_from,
            "to": [to_email],
            "subject": subject,
            "text": body_text,
        }
        if body_html is not None:
            payload["html"] = body_html

        try:
            if self._external_client is not None:
                response = request_with_backoff(
                    self._external_client,
                    "POST",
                    url,
                    max_retries=self.max_retries,
                    base_backoff=self.base_backoff,
                    sleep_fn=self._sleep_fn,
                    headers=headers,
                    json=payload,
                )
            else:
                with httpx.Client(timeout=self.timeout) as client:
                    response = request_with_backoff(
                        client,
                        "POST",
                        url,
                        max_retries=self.max_retries,
                        base_backoff=self.base_backoff,
                        sleep_fn=self._sleep_fn,
                        headers=headers,
                        json=payload,
                    )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise TransientNotificationError(f"Resend network error: {exc}") from exc

        if 200 <= response.status_code < 300:
            logger.info("Sent Resend alert email to %s (status=%d)", to_email, response.status_code)
            return

        detail = response.text[:500]
        if response.status_code in RETRYABLE_STATUS_CODES:
            raise TransientNotificationError(
                f"Resend transient failure HTTP {response.status_code}: {detail}"
            )
        raise PermanentNotificationError(
            f"Resend rejected email HTTP {response.status_code}: {detail}"
        )


def build_notifier(settings: Settings) -> Notifier:
    """Instantiate the configured notifier with ConsoleNotifier fallback when unconfigured."""
    if settings.notifier_provider == "resend":
        key = settings.resend_api_key.strip()
        if not key or key == "your_resend_key":
            logger.warning(
                "NOTIFIER_PROVIDER=resend requested without RESEND_API_KEY; "
                "falling back to ConsoleNotifier."
            )
            return ConsoleNotifier()
        return ResendNotifier(
            api_key=key,
            email_from=settings.email_from,
            timeout=settings.http_timeout_seconds,
            max_retries=settings.http_max_retries,
        )
    return ConsoleNotifier()
