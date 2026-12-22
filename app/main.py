import logging
import time
import uuid

from fastapi import FastAPI, Request, Response

from app.api.health import router as health_router
from app.api.rules import router as api_router
from app.config import get_settings

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger(__name__)

settings = get_settings()

TAGS_METADATA = [
    {"name": "health", "description": "Service, PostgreSQL, and Redis health checks."},
    {
        "name": "rules",
        "description": "Create, query, update, pause, resume, and delete alert rules.",
    },
    {"name": "events", "description": "Paginated alert trigger and email delivery history."},
    {"name": "dev", "description": "Manual evaluation triggers for local demos and testing."},
]

app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description=(
        "Dockerized stock price monitoring and alerting service with "
        "cooldown state machine, Celery workers, PostgreSQL, and Redis."
    ),
    openapi_tags=TAGS_METADATA,
)


@app.middleware("http")
async def request_context_middleware(request: Request, call_next) -> Response:
    """Attach X-Request-ID and X-Process-Time-Ms headers and log request timings."""
    request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
    start = time.perf_counter()
    response = await call_next(request)
    elapsed_ms = (time.perf_counter() - start) * 1000
    response.headers["X-Request-ID"] = request_id
    response.headers["X-Process-Time-Ms"] = f"{elapsed_ms:.2f}"
    logger.info(
        "%s %s -> %d (%.2fms) request_id=%s",
        request.method,
        request.url.path,
        response.status_code,
        elapsed_ms,
        request_id,
    )
    return response


@app.get("/", include_in_schema=False)
def root() -> dict[str, str]:
    """Return service metadata and helpful navigation links."""
    return {
        "service": settings.app_name,
        "version": settings.app_version,
        "health": "/health",
        "docs": "/docs",
    }


app.include_router(health_router)
app.include_router(api_router)
