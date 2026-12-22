from celery import Celery

from app.config import get_settings

settings = get_settings()

celery_app = Celery(
    "stock_scout",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=["app.workers.tasks"],
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    broker_connection_retry_on_startup=True,
    beat_schedule={
        "fetch-and-evaluate-prices": {
            "task": "app.workers.tasks.fetch_and_evaluate_prices",
            "schedule": float(settings.poll_interval_seconds),
        }
    },
)
