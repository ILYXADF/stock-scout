import logging
import time
import uuid
from pathlib import Path
from urllib.parse import parse_qsl, urlencode

from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app import models as _models  # noqa: F401
from app.api.health import router as health_router
from app.api.rules import router as api_router
from app.config import get_settings
from app.db import Base, engine

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger(__name__)

settings = get_settings()

if settings.database_url.startswith("sqlite"):
    Base.metadata.create_all(bind=engine)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PUBLIC_DIR = PROJECT_ROOT / "public"
INDEX_HTML_PATH = PUBLIC_DIR / "index.html"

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


class _VercelPathRewriteMiddleware:
    """Restore original request path when Vercel rewrites to `/api/index.py?__path=$1`."""

    def __init__(self, inner_app) -> None:
        self.inner_app = inner_app

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") == "http":
            qs = scope.get("query_string", b"").decode("latin-1")
            pairs = parse_qsl(qs, keep_blank_values=True)
            rewritten = None
            kept: list[tuple[str, str]] = []
            for k, v in pairs:
                if k == "__path":
                    rewritten = v
                else:
                    kept.append((k, v))
            if rewritten is not None:
                scope = dict(scope)
                scope["path"] = "/" + rewritten.lstrip("/")
                scope["raw_path"] = scope["path"].encode("latin-1")
                scope["query_string"] = urlencode(kept).encode("latin-1")
        await self.inner_app(scope, receive, send)


app.add_middleware(_VercelPathRewriteMiddleware)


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
def root(request: Request) -> Response:
    """Serve shadcn/ui SPA to browsers, or service metadata JSON to API clients."""
    accept = request.headers.get("accept", "")
    if "text/html" in accept and INDEX_HTML_PATH.exists():
        return HTMLResponse(content=INDEX_HTML_PATH.read_text(encoding="utf-8"))
    return JSONResponse(
        content={
            "service": settings.app_name,
            "version": settings.app_version,
            "health": "/health",
            "docs": "/docs",
        }
    )


app.include_router(health_router)
app.include_router(api_router)

ASSETS_DIR = PUBLIC_DIR / "assets"
if ASSETS_DIR.is_dir():
    app.mount("/assets", StaticFiles(directory=str(ASSETS_DIR)), name="assets")
