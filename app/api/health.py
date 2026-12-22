from collections.abc import Generator

from fastapi import APIRouter, Depends, status
from fastapi.responses import JSONResponse
from redis import Redis
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.schemas import HealthResponse

router = APIRouter(tags=["health"])


def get_redis_client() -> Generator[Redis, None, None]:
    """Yield a short-timeout Redis client for health checks."""
    client = Redis.from_url(
        get_settings().redis_url,
        socket_connect_timeout=2,
        socket_timeout=2,
    )
    try:
        yield client
    finally:
        client.close()


@router.get(
    "/health",
    response_model=HealthResponse,
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": HealthResponse}},
)
def health_check(
    db: Session = Depends(get_db),
    redis_client: Redis = Depends(get_redis_client),
) -> HealthResponse | JSONResponse:
    """Verify PostgreSQL and Redis connectivity."""
    db_status = "ok"
    redis_status = "ok"
    healthy = True

    try:
        db.execute(text("SELECT 1"))
    except Exception as exc:
        db_status = f"error: {exc}"
        healthy = False

    try:
        if not redis_client.ping():
            redis_status = "error: ping returned False"
            healthy = False
    except Exception as exc:
        redis_status = f"error: {exc}"
        healthy = False

    payload = HealthResponse(
        status="ok" if healthy else "degraded",
        database=db_status,
        redis=redis_status,
    )
    if not healthy:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content=payload.model_dump(),
        )
    return payload
