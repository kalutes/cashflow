from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from app import db as app_db
from app.auth import PasswordAuthMiddleware
from app.config import settings
from app.db import Base, engine
from app.mcp_server import create_mcp_http_app, mcp_server
import app.models  # noqa: F401
from app.routers import accounts, auth, cashflow, health, statements, sync, transactions
from app.scheduler import build_scheduler
from app.services.spenders import ensure_spender_schema_and_backfill

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")
logger = logging.getLogger(__name__)


class _McpDispatchApp:
    """ASGI dispatcher forwarding /mcp to the active lifespan's Streamable HTTP MCP app."""

    app: ASGIApp | None = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self.app is None:
            raise RuntimeError("MCP server is not running")
        await self.app(scope, receive, send)


_mcp_dispatch = _McpDispatchApp()


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    Base.metadata.create_all(bind=engine)
    with app_db.SessionLocal() as db:
        ensure_spender_schema_and_backfill(engine, db)

    scheduler = None
    if settings.enable_scheduler:
        scheduler = build_scheduler()
        scheduler.start()
        logger.info("Background sync scheduler started (tz=%s)", settings.sync_timezone)

    _mcp_dispatch.app = create_mcp_http_app()
    async with mcp_server.session_manager.run():
        try:
            yield
        finally:
            _mcp_dispatch.app = None
            if scheduler is not None:
                scheduler.shutdown(wait=False)


app = FastAPI(
    title="Cashflow API",
    version="0.1.0",
    description="Self-hosted US/JP multi-currency cashflow aggregation backend, PWA & MCP server.",
    lifespan=lifespan,
)

app.add_middleware(PasswordAuthMiddleware)

app.include_router(health.router)
app.include_router(auth.router)
app.include_router(sync.router)
app.include_router(statements.router)
app.include_router(accounts.router)
app.include_router(transactions.router)
app.include_router(cashflow.router)
app.router.routes.append(Route("/mcp", endpoint=_mcp_dispatch))


def _find_static_dir() -> Path | None:
    for candidate in (Path("/app/static"), Path(__file__).resolve().parents[2] / "frontend" / "dist"):
        if (candidate / "index.html").is_file():
            return candidate
    return None


STATIC_DIR = _find_static_dir()
if STATIC_DIR is not None:
    assets_dir = STATIC_DIR / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_spa(full_path: str) -> FileResponse:
        if (
            full_path.startswith("api/")
            or full_path.startswith("mcp/")
            or full_path in ("api", "mcp", "docs", "redoc", "openapi.json")
        ):
            raise HTTPException(status_code=404, detail="Not found")
        candidate = (STATIC_DIR / full_path).resolve()
        if full_path and candidate.is_file() and str(candidate).startswith(str(STATIC_DIR.resolve())):
            return FileResponse(candidate)
        return FileResponse(STATIC_DIR / "index.html")

