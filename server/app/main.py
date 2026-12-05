"""FastAPI application factory. Run with: uvicorn app.main:create_app --factory --workers 1"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sys
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from . import admin, auth, collector, db, ingest, views
from .config import ConfigError, Settings, load_settings

log = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    start_collector: bool = True,
    oidc_client_kwargs: dict | None = None,  # tests only (e.g. an httpx mock transport)
) -> FastAPI:
    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # no per-request logs of OIDC calls
    if settings is None:
        try:
            settings = load_settings()
        except ConfigError as e:
            print(e, file=sys.stderr)
            raise SystemExit(1) from None

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        db.init_db(settings.db_path)
        task = None
        if start_collector:
            task = asyncio.create_task(collector.run(settings), name="collector")
        try:
            yield
        finally:
            if task:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.oauth = auth.build_oauth(settings, **(oidc_client_kwargs or {}))
    # Middleware added last runs first: the session must be loaded before the login guard.
    app.add_middleware(auth.RequireLogin)
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.session_secret,
        session_cookie=auth.SESSION_COOKIE,
        max_age=auth.SESSION_MAX_AGE,
        same_site="lax",
        https_only=True,
    )
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
    app.include_router(auth.router)
    app.include_router(admin.router)
    app.include_router(ingest.router)
    app.include_router(views.router)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        detail = exc.detail if isinstance(exc.detail, str) and exc.status_code != 404 else "Seite nicht gefunden."
        return views.TEMPLATES.TemplateResponse(
            request, "denied.html",
            {"title": "Das hat nicht geklappt", "text": detail, "action": "/", "action_label": "Zur Startseite"},
            status_code=exc.status_code,
        )

    @app.get("/favicon.ico")
    def favicon():
        return Response(status_code=204, headers={"Cache-Control": "max-age=86400"})

    @app.get("/healthz")
    def healthz():
        try:
            conn = db.connect(settings.db_path)
            try:
                conn.execute("SELECT 1 FROM intervals LIMIT 1")
            finally:
                conn.close()
        except Exception:
            log.exception("health check failed")
            return JSONResponse({"status": "error"}, status_code=503)
        return {"status": "ok"}

    return app
