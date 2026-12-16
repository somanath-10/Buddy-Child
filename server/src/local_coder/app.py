import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from local_coder.api.routes import public, router
from local_coder.core.constants import ROOT
from local_coder.repositories.store import Conflict, Store
from local_coder.services.runs import RunService


def load_token(control: Path) -> str:
    control.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(control, 0o700)
    path = control / "session.token"
    if not path.exists():
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(32))
    return path.read_text().strip()


def create_app(control: Path | None = None, token: str | None = None) -> FastAPI:
    control = control or ROOT / ".runtime" / "control"
    store = Store(control / "studio.sqlite3")
    store.recover()
    service = RunService(store)

    @asynccontextmanager
    async def lifespan(app):
        yield
        service.close()

    app = FastAPI(
        title="Local Coder Studio API",
        version="0.1.0",
        lifespan=lifespan,
        description="Local-only coding orchestration with mandatory human approval before every model and tool action.",
        servers=[{"url": "http://127.0.0.1:8787", "description": "Local development machine"}],
        openapi_tags=[{"name": name} for name in ["system", "runs", "approvals", "artifacts"]],
    )
    app.state.store, app.state.service = store, service
    app.state.token = token or load_token(control)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])

    @app.middleware("http")
    async def local_boundary(request: Request, call_next):
        origin = request.headers.get("origin")
        if origin and origin not in {
            "http://127.0.0.1:8787",
            "http://localhost:8787",
            "http://127.0.0.1:5173",
            "http://localhost:5173",
        }:
            return JSONResponse({"detail": "Cross-origin control requests are not allowed"}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(Conflict)
    async def conflict_handler(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(ValueError)
    async def validation_handler(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=422)

    app.include_router(public)
    app.include_router(router)
    client = ROOT / "client" / "dist"
    if client.is_dir():
        app.mount("/", StaticFiles(directory=client, html=True), name="client")
    return app
