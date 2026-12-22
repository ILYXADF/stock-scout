import logging

from fastapi import FastAPI

from app.api.health import router as health_router
from app.api.rules import router as api_router
from app.config import get_settings

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)

settings = get_settings()

app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description=(
        "Dockerized stock price monitoring and alerting service with "
        "cooldown state machine, Celery workers, PostgreSQL, and Redis."
    ),
)

app.include_router(health_router)
app.include_router(api_router)
